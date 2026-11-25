# user/services/auth_service.py
import logging
import os
from datetime import timedelta
from fastapi import Depends, HTTPException, status
from fastapi.security import OAuth2PasswordBearer
from jose import JWTError, jwt
from common.schemas.token_schema import TokenData
from user.repositories.user_repository import UserRepository
from common.schemas.user_schema import UserSchema
from common.utils.result_util import ResultUtil
from common.utils.jwt_util import create_access_token, get_secret_key
from common.utils.token_redis import save_login_token

# 直接从环境变量读取配置
SECRET_KEY = os.getenv("SECRET_KEY")
ALGORITHM = os.getenv("ALGORITHM")
ACCESS_TOKEN_EXPIRE_MINUTES = int(os.getenv("ACCESS_TOKEN_EXPIRE_MINUTES"))

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="token")
logger = logging.getLogger(__name__)


class AuthService:
    def __init__(self, user_repository: UserRepository):
        self.user_repository = user_repository

    async def login(self, userAccount: str, password: str, ip: str = ""):
        user = self.user_repository.get_user_by_user_account(userAccount, password)
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="账号或者密码不正确",
                headers={"Authorization": "Bearer"},
            )

        access_token_expires = timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)
        user_data = ResultUtil.convert_snake_to_camel(UserSchema.model_validate(user).dict())
        access_token = create_access_token(
            data={"sub": user_data},
            expires_delta=access_token_expires
        )
        # 把 token 写入 Redis（key = md5(token)，value = userId），供网关校验登录态
        save_login_token(access_token, user.id, ACCESS_TOKEN_EXPIRE_MINUTES * 60)
        logger.warning(f"[token]: token={access_token}")

        # 异步记录登录日志
        from user.services.login_log_service import record_login_log
        record_login_log(user.id, ip, "login")

        return ResultUtil.success(
            camel_data=user_data,
            token=access_token
        )

    async def get_current_user(self, token: str = Depends(oauth2_scheme)):
        credentials_exception = HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Could not validate credentials",
            headers={"Authorization": "Bearer"},
        )
        try:
            payload = jwt.decode(token, get_secret_key(), algorithms=[ALGORITHM])
            username: str = payload.get("sub")
            if username is None:
                raise credentials_exception
            token_data = TokenData(username=username)
        except JWTError:
            raise credentials_exception

        user = await self.user_repository.get_user_by_username(token_data.username)
        if user is None:
            raise credentials_exception
        return user