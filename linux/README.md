# Ubuntu 单机部署

适用于 Ubuntu 22.04 x86_64。单进程运行，默认仅监听 127.0.0.1:18763。无需向公网放行端口。

1. 创建专用低权限用户和组 shenglang。在 /opt/shenglang/venv 建立 Python 虚拟环境并安装 requirements.txt。将 backend 和 frontend 放到 /opt/shenglang/app 下。创建仅服务账户可写的 app/data。
2. 安装 Google Chrome、中文字体及所需运行库，修改服务文件中的 COLLECTOR_CHROME 指向实际 Chrome 可执行文件。保留浏览器沙箱。
3. 在 app/.env 设置 APP_ENV=production、APP_HOST=127.0.0.1、APP_PORT=18763 和单独随机生成的 SECRET_KEY、ADMIN_PASSWORD、DOUYIN_WEBHOOK_TOKEN。配置文件仅允许管理员和服务组读取。首次启动会创建 admin 账户。
4. 将 shenglang.service 放入 /etc/systemd/system，执行 systemctl daemon-reload 和 systemctl enable --now shenglang。使用 curl -fsS http://127.0.0.1:18763/health 确认调度协程存在。检查任务运行记录判断实际采集结果。
5. 使用受信任的 SSH 客户端执行 ssh -N -L 127.0.0.1:18763:127.0.0.1:18763 user@host，然后访问 http://127.0.0.1:18763。首次登录抖音及平台验证需人工完成。勿将 SSH 账户分享给销售。
