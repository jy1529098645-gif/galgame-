# galgame 剧本工作室（公网部署版）

把本地 NovelOS 的 **VN 剧本工作室**（`nv vn serve`）打包成可公开访问的 Web 服务，
任何人都能用浏览器在任意设备上打开：左侧选场景 → 中间编辑保存 → 右侧 预览 / 全流程 /
交互式地图 / 试玩(ADV) / 统计 / 校验。

> ⚠️ **这是完全开放的工作室**：访问者可以编辑、删除、重写场景。公网上等于任何人都能改你的剧本。
> 想限制请加密码层或改成只读，再重新部署。

---

## 一键部署到 Railway

1. 打开 https://railway.app → **New Project** → **Deploy from GitHub repo**。
2. 选择本仓库 `galgame-`。Railway 会自动识别 `Dockerfile` 并构建。
3. 部署完成后，在服务的 **Settings → Networking → Generate Domain** 生成公网域名。
4. 用那个域名（`https://xxx.up.railway.app`）即可在任何设备打开剧本工作室。

端口无需配置：容器读取 Railway 注入的 `$PORT`，并绑定 `0.0.0.0`（见 `server.py`）。

### 可选：启用 LLM 重写功能

工作室里的「一键重写单场 / 顾问 / 企划」等需要大模型。仓库**不含密钥**。
在 Railway 服务的 **Variables** 里按需添加：

| 变量 | 说明 |
|------|------|
| `DEEPSEEK_API_KEY` | DeepSeek key（对白生成，便宜） |
| `OPENAI_API_KEY` | OpenAI key（企划/审计，可选） |

不填也能正常用浏览/编辑/预览/地图/试玩/校验/导出，只是 LLM 按钮会失败。

---

## 目录结构

```
galgame-deploy/
├── server.py        # 部署入口：设 NV_PROJECT / VN_HOST / 物化密钥，调 vn.cmd_serve
├── Dockerfile       # python:3.12-slim + UTF-8 locale
├── railway.json     # Railway 用 Dockerfile 构建
├── requirements.txt # flask + openai
├── 工具/            # NovelOS 工具链（vn.py 等；不含 .keys.env）
└── 书/              # 剧本项目数据（剧本/设定/大纲/.nv）—— NV_PROJECT 指向这里
```

## 本地试跑

```bash
pip install -r requirements.txt
PORT=8771 python server.py
# 浏览器开 http://localhost:8771
```

> ⚠️ Railway 容器文件系统是临时的：通过网页做的编辑在重新部署/重启后会丢失。
> 想让公网编辑长期保留，需挂 Railway Volume 到 `书/剧本`，或定期把改动 commit 回仓库。
