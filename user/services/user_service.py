# user/services/user_service.py
import os
import random
import redis
from datetime import timedelta
from typing import Optional
from fastapi import Depends, HTTPException, status, UploadFile, File
from fastapi.logger import logger
from sqlalchemy.orm import Session

from common.schemas.user_schema import UserSchema
from user.repositories.user_repository import UserRepository
from user.schemas.user_schema import UserCreate, UserUpdate, PasswordChange, ResetPasswordConfirm, MailRequest
from common.config.common_database import get_db
from common.utils.jwt_util import create_access_token
from common.utils.result_util import ResultEntity, ResultUtil
from common.utils.token_redis import (DEFAULT_TOKEN_TTL_SECONDS, remove_login_token,
                                      save_login_token)

# 直接从环境变量读取配置
REDIS_URL = os.getenv("REDIS_URL")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES"))
# 头像存储：URL 前缀（返回给前端）与文件系统保存目录
AVATER_URL_PREFIX = os.getenv("AVATER_PATH", "/static/user/avater")
AVATER_UPLOAD_PATH = os.getenv("AVATER_UPLOAD_PATH", "/Users/wuwenqiang/Documents/static/user/avater")


class UserService:
    def __init__(self, db: Session = Depends(get_db)):
        self.user_repository = UserRepository(db)
        self.redis = redis.Redis.from_url(REDIS_URL)

    async def register_user(self, user: UserCreate) -> ResultEntity:
        if self.user_repository.verify_user(user.user_account):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Username already registered"
            )

        if self.user_repository.get_user_by_email(user.email):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email already registered"
            )

        db_user = self.user_repository.create_user(user)
        access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        user_data = UserSchema.model_validate(db_user).dict()
        access_token = create_access_token(
            data={"sub": user_data},
            expires_delta=access_token_expires
        )
        # 注册即登录：token 写入 Redis（key = md5(token)，value = userId）
        save_login_token(access_token, db_user.id, ACCESS_TOKEN_EXPIRE_MINUTES * 60)
        return ResultUtil.success(
            camel_data=user_data,
            token=access_token
        )

    async def get_user_data(self, current_user_id: str, old_token: Optional[str] = None) -> ResultEntity:
        user = self.user_repository.get_user_by_id(current_user_id)
        user_data = UserSchema.model_validate(user).dict()
        # 生成新的访问令牌，默认30天有效期
        token = create_access_token(data={"sub": user_data})

        # 换 token：旧 token 从 Redis 移除，新 token 写入 Redis（key = md5(token)，value = userId）
        if old_token:
            remove_login_token(old_token)
        save_login_token(token, current_user_id, DEFAULT_TOKEN_TTL_SECONDS)

        # 直接返回封装好的ResultEntity
        return ResultUtil.success(
            data=user_data,
            token=token
        )

    async def update_user(self, user_id: str, user: UserUpdate) -> ResultEntity:
        db_user = self.user_repository.update_user(user_id, user)
        if db_user is None:
            raise HTTPException(status_code=404, detail="User not found")
        return ResultUtil.success(data=1)

    async def update_password(self, user_account: str, password_change: PasswordChange) -> ResultEntity:
        # 使用同步调用
        user = self.user_repository.verify_password(user_account, password_change.oldPassword)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="旧密码不正确"
            )

        # 更新密码
        success = self.user_repository.update_password(user.id, password_change.newPassword)
        return ResultUtil.success(data=1 if success else 0)

    async def send_email_verify_code(self, mail_request: MailRequest) -> ResultEntity:
        if not self.user_repository.get_user_by_email(mail_request.email):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Email not registered"
            )

        code = random.randint(1000, 9999)
        await self.redis.setex(mail_request.email, timedelta(minutes=5), code)
        print(f"Verification code for {mail_request.email}: {code}")
        return ResultUtil.success(msg="验证码发送成功，请在五分钟内完成操作")

    async def reset_password(self, reset_request: ResetPasswordConfirm) -> ResultEntity:
        stored_code = self.redis.get(reset_request.email)
        if stored_code is None or stored_code.decode('utf-8') != reset_request.code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid verification code"
            )

        user = self.user_repository.get_user_by_email(reset_request.email)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        self.user_repository.update_password(user.id, reset_request.new_password)

        access_token_expires = timedelta(minutes=settings.access_token_expire_minutes)
        user_data = UserSchema.model_validate(user).dict()
        access_token = create_access_token(
            data={"sub": user_data},
            expires_delta=access_token_expires
        )
        # 重置密码后签发的新 token 也写入 Redis（key = md5(token)，value = userId）
        save_login_token(access_token, user.id, settings.access_token_expire_minutes * 60)
        return ResultUtil.success(
            camel_data=user_data,
            token=access_token
        )

    async def login_by_email(self, mail_request: MailRequest) -> ResultEntity:
        stored_code = self.redis.get(mail_request.email)
        if stored_code is None or stored_code.decode('utf-8') != mail_request.code:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid verification code"
            )

        user = self.user_repository.get_user_by_email(mail_request.email)
        if not user:
            raise HTTPException(status_code=404, detail="User not found")

        access_token_expires = timedelta(minutes=settings.access_token_expire_minutes)
        user_data = UserSchema.model_validate(user).dict()
        access_token = create_access_token(
            data={"sub": user_data},
            expires_delta=access_token_expires
        )
        # 邮箱验证码登录成功：token 写入 Redis（key = md5(token)，value = userId）
        save_login_token(access_token, user.id, settings.access_token_expire_minutes * 60)
        return ResultUtil.success(
            camel_data=user_data,
            token=access_token
        )

    async def verify_user(self, user: UserCreate) -> ResultEntity:
        user_account_count = self.user_repository.verify_user(user.user_account)
        return ResultUtil.success(data=user_account_count)

    async def search_tenant_users(self, keyword: str, tenant_id: str, skip: int = 0,
                                            limit: int = 100) -> ResultEntity:
        """
        模糊查询用户列表，并标记用户是否在指定租户中
        :param keyword: 搜索关键词
        :param tenant_id: 租户ID
        :param skip: 跳过记录数
        :param limit: 返回记录数
        :return: 用户列表和总数（包含租户关联标识）
        """
        # 查询用户列表（包含租户标识）
        users_with_flag = self.user_repository.search_tenant_users(keyword, tenant_id, skip, limit)
        total = self.user_repository.count_search_users(keyword)

        # 构建返回数据
        user_list = []
        for user, in_tenant_flag in users_with_flag:
            user_data = UserSchema.model_validate(user).dict()
            user_data['checked'] = in_tenant_flag  # 添加租户标识字段
            user_list.append(user_data)

        return ResultUtil.success(data=user_list,total = total)

    async def update_avater(self, user_id: str, file: UploadFile) -> ResultEntity:
        """
        修改头像（文件上传方式）
        :param user_id: 当前用户ID（由网关透传）
        :param file: 上传的头像文件
        :return: 新头像 URL
        """
        if not file or not file.filename:
            return ResultUtil.fail(data=None, msg="请选择文件")

        try:
            # 获取文件扩展名
            ext = ""
            if "." in file.filename:
                ext = file.filename.rsplit(".", 1)[1].lower()

            # 验证文件类型
            allowed_ext = {"jpg", "jpeg", "png", "gif", "bmp"}
            if ext not in allowed_ext:
                return ResultUtil.fail(data=None, msg="不支持的图片格式，仅支持 jpg、jpeg、png、gif、bmp 格式")

            # 生成新文件名并保存
            import uuid
            img_name = uuid.uuid4().hex + "." + ext
            save_path = os.path.join(AVATER_UPLOAD_PATH, img_name)
            os.makedirs(os.path.dirname(save_path), exist_ok=True)

            content = await file.read()
            with open(save_path, "wb") as f:
                f.write(content)

            # 更新数据库头像地址（存完整 URL 路径，与现有数据一致）
            avater_url = AVATER_URL_PREFIX.rstrip("/") + "/" + img_name
            self.user_repository.update_avater(user_id, avater_url)

            return ResultUtil.success(data=avater_url)

        except Exception as e:
            logger.error(f"修改头像失败: {str(e)}", exc_info=True)
            return ResultUtil.fail(data=None, msg=f"修改头像失败: {str(e)}")