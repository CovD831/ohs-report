# EHS 8步人机协同预评价工作台 — 新购域名解析与云服务器一键部署指南

本指南使用 **Docker + Caddy v2** 将工作台一键部署到云服务器，自动完成前端打包、后端服务启动与 **Let's Encrypt HTTPS 证书自动签发/续期**，并提供 **HTTP Basic Auth 访问控制**与**大模型写接口防刷限流**。

---

## 0. 前置条件

- 一台公网 Linux 云服务器（建议 2C4G 以上，已安装 Docker Engine 与 Docker Compose v2 插件）
- 一个已购域名（例如 `ehs.your-company.com`）

---

## 1. 域名 DNS 解析设置

登录域名注册商或 DNS 控制台（如阿里云 DNS / Cloudflare / 腾讯云 DNSPod），新增一条 **A 记录**：

| 记录类型 | 主机记录 | 记录值 | TTL |
| --- | --- | --- | --- |
| `A` | `ehs`（或 `@` 根域名） | `<你的云服务器公网 IP>` | `600`（默认即可） |

在本地终端确认域名已解析到服务器公网 IP：

```bash
dig +short ehs.your-company.com
```

---

## 2. 云服务器防火墙 / 安全组放行

在云厂商控制台（安全组）与系统防火墙（如 `ufw` / `firewalld`）中放行以下端口，**无需对外暴露 `8000` 端口**：

- `80/TCP`（HTTP 自动跳转 HTTPS 及 Let's Encrypt ACME 验证必需）
- `443/TCP`（HTTPS 访问）
- `443/UDP`（可选，HTTP/3 加速）

如果服务器启用了 `ufw`：

```bash
sudo ufw allow 80/tcp
sudo ufw allow 443/tcp
sudo ufw allow 443/udp
```

---

## 3. 拉取代码并配置生产环境变量（3 分钟完成）

在云服务器上进入项目目录（确保 `data/knowledge/standards_kb.sqlite` 与 `data/knowledge/experience_flywheel.sqlite` 已就位）：

```bash
# 1) 创建可写持久化目录与经验飞轮数据库文件（若尚未存在）
mkdir -p data/workspace
touch data/knowledge/experience_flywheel.sqlite

# 2) 复制生产环境变量模板
cp deploy/.env.production.example deploy/.env
```

编辑 `deploy/.env`，至少填写以下 4 项：

```bash
# 绑定已解析到本机的域名（Caddy 会自动申请免费 HTTPS 证书）
EHS_DOMAIN=ehs.your-company.com

# 内部访问账号与强密码（浏览器访问域名将弹出原生账号密码输入框，建议至少 16 位）
EHS_WEB_AUTH_USER=ehs
EHS_WEB_AUTH_PASSWORD=请替换为高强度随机密码

# 昂贵 LLM/上传写接口限流（次/分钟/IP）
EHS_RATE_LIMIT_WRITE_RPM=30

# 大模型接口配置
EHS_LLM_BASE_URL=https://api.openai.com/v1
EHS_LLM_API_KEY=sk-请替换为你的真实API密钥
EHS_LLM_MODEL=gpt-4.1
```

---

## 4. 一键构建并启动

在仓库根目录执行：

```bash
docker compose -f deploy/docker-compose.yml up -d --build
```

查看容器运行与健康检查状态：

```bash
docker compose -f deploy/docker-compose.yml ps
docker compose -f deploy/docker-compose.yml logs -f --tail=100
```

确认健康探针返回正常（`/api/healthz` 免鉴权放行，方便监控探活）：

```bash
curl -fsS https://ehs.your-company.com/api/healthz
# 预期输出: {"status":"ok","service":"ehs-workbench"}
```

打开浏览器访问 `https://ehs.your-company.com`，在弹出的系统登录框输入 `EHS_WEB_AUTH_USER` 与 `EHS_WEB_AUTH_PASSWORD` 即可进入工作台。

---

## 5. 日常运维：改密码、备份与版本热更新

### 5.1 修改内部访问密码或调整限流阈值

修改 `deploy/.env` 中的 `EHS_WEB_AUTH_USER`、`EHS_WEB_AUTH_PASSWORD` 或 `EHS_RATE_LIMIT_WRITE_RPM` 后执行：

```bash
docker compose -f deploy/docker-compose.yml up -d --force-recreate ehs-workbench
```

> 说明：`EHS_WEB_AUTH_PASSWORD` 为空时鉴权自动关闭；上线公网时请务必保持非空强密码。

### 5.2 数据备份（只读国标库无需备份改写）

所有业务状态、上传原件、导出 `.docx` 与经验沉淀均持久化在宿主机：

- `data/workspace/`（项目状态 JSON、企业上传收资、导出报告、LLM 缓存）
- `data/knowledge/experience_flywheel.sqlite`（经验飞轮数据库）
- `data/knowledge/standards_kb.sqlite` 在容器内以 `:ro` 只读挂载保护，不会被运行期写入污染。

建议每日定时打包备份：

```bash
tar -czf ehs-backup-$(date +%Y%m%d_%H%M%S).tar.gz \
  data/workspace \
  data/knowledge/experience_flywheel.sqlite
```

### 5.3 版本热更新

```bash
git pull
docker compose -f deploy/docker-compose.yml up -d --build
```

---

## 6. 重要架构约束与排查

1. **为什么 Uvicorn 必须固定 `--workers 1`**：工作台状态仓储依赖进程内项目级 `RLock`、后台异步分节成文线程以及内存滑动窗口限流器，保持单进程多线程可确保多接口并发读写严格一致。
2. **HTTPS 证书申请失败排查**：确认域名 A 记录已生效、云服务器 `80/443` 端口未被 Nginx/Apache 占用且云安全组已放行，然后查看 Caddy 日志：
   ```bash
   docker compose -f deploy/docker-compose.yml logs caddy
   ```
3. **本地容器调试（无公网域名）**：将 `deploy/.env` 中 `EHS_DOMAIN=localhost`，启动后访问 `https://localhost`（浏览器信任 Caddy 本地自签证书即可）。
