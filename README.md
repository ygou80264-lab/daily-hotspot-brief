# 每日热点简报（全自动手机版）

零第三方依赖，每天自动在云端抓取新闻（重点聚焦 **AI 与前沿科技、宏观经济与金融、商业/产业/能源、国际局势与重大政策**），调用 DeepSeek 提炼去重并发布到手机网页，支持微信推送与历史归档。

## 手机端 3 分钟部署指南

1. **上传文件**：在 GitHub 新建一个公开仓库，把全部文件（包含 `.github/workflows/`）上传进去。
2. **配置 API Key**：进入仓库 `Settings` -> `Secrets and variables` -> `Actions` -> `New repository secret`：
   - Name 填：`DEEPSEEK_API_KEY`
   - Secret 填：你的 DeepSeek API Key
3. **开启网页托管**：进入仓库 `Settings` -> `Pages`，将 `Source` 改为 **`GitHub Actions`**。
4. **立即测试**：进入顶部 `Actions` -> 选 `Daily Hotspot Brief` -> 点 `Run workflow`。等待变绿后即可访问。
5. **变成手机 App**：用手机浏览器打开网址，选择「添加到主屏幕」，以后每天直接点图标看最新简报。

## 微信每日推送配置（可选，三选一即可）

在仓库 `Settings` -> `Secrets and variables` -> `Actions` 中添加以下任意一组 Secret，每天部署验活完成后会自动推送 Top 5 摘要与页面链接到微信（未配置则自动跳过）：

- **Server酱（Turbo 或 Server酱³）**：添加 `SERVERCHAN_SENDKEY`
- **PushPlus**：添加 `PUSHPLUS_TOKEN`（群组推送可额外添加 `PUSHPLUS_TOPIC`）
- **WxPusher**：添加 `WXPUSHER_APP_TOKEN`，以及 `WXPUSHER_UIDS`（多个 UID 用逗号分隔，或配置 `WXPUSHER_TOPIC_IDS`）

## 仅修改前端样式/渲染时快速部署（不消耗 AI Token）

公共样式位于 `assets/style.css`，首页与所有历史页面共享。
修改 `assets/**` 或 `generate_brief.py` 并推送到 `main` 后，工作流 **Redeploy Pages Only** 会自动基于 `history/` 中最新一期 JSON 纯重渲染首页及全部历史页并部署（约 20 秒，不调用 DeepSeek API），也可以在 Actions 页面随时手动点击触发。
