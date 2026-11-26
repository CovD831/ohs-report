# ============================================================================
# Stage 1: 构建前端 React + Vite 静态产物 (`src/ehs_eval/web/static/`)
# ============================================================================
FROM node:20-alpine AS frontend-builder

WORKDIR /app/frontend

# 优先拷贝依赖清单以充分利用 Docker 构建缓存
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci

COPY frontend/ ./
# vite.config.ts 将产物输出至 ../src/ehs_eval/web/static/
RUN npm run build


# ============================================================================
# Stage 2: Python 3.12 生产运行镜像（含 Noto CJK 中文公文绘图字体）
# ============================================================================
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app

# 1. 安装中文字体（保证 diagram_renderer.py 在 Linux 容器内渲染 300-DPI 工程图不缺字/不报错）及 curl 健康探针
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-noto-cjk \
    curl \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && (command -v fc-cache >/dev/null 2>&1 && fc-cache -f || true)

# 2. 读取根目录 pyproject.toml 安装项目包与 Web 运行时依赖
COPY pyproject.toml README.md ./
COPY src/ ./src/
RUN pip install --no-cache-dir . \
    "fastapi>=0.115" \
    "uvicorn[standard]>=0.32" \
    "python-multipart>=0.0.12" \
    "pillow>=11.0"

# 3. 拷贝辅助脚本、知识库目录及 Stage 1 编译好的前端静态资源
COPY scripts/ ./scripts/
COPY data/knowledge/ ./data/knowledge/
COPY --from=frontend-builder /app/src/ehs_eval/web/static/ ./src/ehs_eval/web/static/

# 确保默认运行时数据挂载点存在
RUN mkdir -p /app/data/workspace/workbench /app/data/workspace/projects /app/data/raw_projects /app/data/corpus

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:8000/api/healthz || exit 1

# 必须严格保持单进程多线程 (--workers 1)：
# WorkbenchStateStore 依赖进程内项目级 threading.RLock，WorkflowEngine 后台分节成文线程与
# SlidingWindowRateLimiter 内存滑动窗口均位于单进程内存中；多 worker 会导致状态锁分裂与轮询不一致。
CMD ["uvicorn", "ehs_eval.web.app:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "1"]
