# pay/main.py
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pay.routers import pay_router
from common.config.common_database import engine, Base
from common.utils.service_registry import service_registry

# 创建数据库表（如果表不存在）
Base.metadata.create_all(bind=engine)

app = FastAPI(title="Pay Service", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 注册路由
app.include_router(pay_router.router)


@app.get("/")
async def root():
    return {"message": "Pay Service is running"}


@app.get("/health")
async def health_check():
    return {"status": "healthy", "service": "pay"}


def create_app():
    """创建应用（用于Nacos注册）"""
    return app


# 注册到Nacos
@service_registry.register(
    service_name="pay-service",
    port=4012,
    ip="0.0.0.0"
)
def start_app():
    return app


if __name__ == "__main__":
    import uvicorn
    start_app()
    uvicorn.run(app, host="0.0.0.0", port=4012)
