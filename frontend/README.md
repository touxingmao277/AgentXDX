# 前端工作台

按[快速启动](../README.md#快速启动)运行 Docker Compose，访问 [工作台](http://127.0.0.1:5173)。Nginx 将同源的 `/api/` 请求和 WebSocket 连接转给后端，直接打开 HTML 文件无法连接服务。

[main.js](main.js) 管理会话、研究进度和报告，[documents.js](documents.js) 管理上传和资料选择。修改后可按[开发指南](../docs/development.md#完整回归)检查脚本语法。
