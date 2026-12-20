# Teaching Assistant：云端开发快照

这是从 Windows 当前工作区复制的后端、框架依赖声明、内置课堂预览和测试。包含尚未提交的应用代码，不含 Windows 上的 .env、密钥、数据库、真实课堂录音/材料、设计截图或本地虚拟环境。这不是完整项目备份，也不会与 Windows 自动同步。

## 在新 Linux 工作区开跑

依赖：Python 3.11+、Node.js（预览测试）、可取得项目依赖。

```bash
python -m venv .venv
.venv/bin/pip install -e './backend[dev]'
bash verify-cloud.sh
```

脚本在环回地址启动 FastAPI，以模拟模型、临时存储、禁用代码执行功能的设置，检查健康接口、课堂预览和课程接口，并运行选定测试。退出时关闭测试服务器。不要把开发版直接公开到互联网。

这个包用于验证与交接。要让 Codex 长期跟进最新版，可接入一个获准的私有 Git 仓库；要给手机或他人长期访问课堂系统，需要另行部署，并配置访问控制、持久存储和模型授权。
