#!/bin/bash

echo "========================================"
echo "  FastAPI 微服务启动器 (Nacos版本)"
echo "========================================"
echo ""

# 激活虚拟环境
source .venv/bin/activate

# 启动所有服务（后台运行）
python -m uvicorn user.main:app --reload --port 4005 --host 0.0.0.0 &
sleep 2

python -m uvicorn chat.main:app --reload --port 4006 --host 0.0.0.0 &
sleep 2

python -m uvicorn tenant.main:app --reload --port 4007 --host 0.0.0.0 &
sleep 2

python -m uvicorn prompt.main:app --reload --port 4008 --host 0.0.0.0 &
sleep 2

python -m uvicorn agent.main:app --reload --port 4010 --host 0.0.0.0 &  # 新增
sleep 2

python -m uvicorn gateway.main:app --reload --port 4009 --host 0.0.0.0 &

# start_with_nacos.sh - 在 agent 服务之后添加

python -m uvicorn music.main:app --reload --port 4002 --host 0.0.0.0 &

python -m uvicorn social.main:app --reload --port 4003 --host 0.0.0.0 &

sleep 2

python -m uvicorn circle.main:app --reload --port 4004 --host 0.0.0.0 &

sleep 2

python -m uvicorn pay.main:app --reload --port 4012 --host 0.0.0.0 &

sleep 2
echo ""
echo "所有服务已启动"
echo "========================================"
echo "Gateway:    http://localhost:4009"
echo "User:       http://localhost:4005"
echo "Chat:       http://localhost:4006"
echo "Tenant:     http://localhost:4007"
echo "Prompt:     http://localhost:4008"
echo "Agent:      http://localhost:4010"
echo "Company:    http://localhost:4011"
echo "Music:      http://localhost:4002"
echo "Social:     http://localhost:4003"  # 新增
echo "Circle:     http://localhost:4004"
echo "Pay:        http://localhost:4012"
echo "========================================"

echo ""
echo "Nacos控制台: http://localhost:8848/nacos"
echo "账号/密码: nacos/nacos"
echo ""

wait