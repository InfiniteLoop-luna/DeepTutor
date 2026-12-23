# DeepTutor 远程桌面客户端

Windows x64 便携版。将 ZIP 完整解压到下载目录或其他常用文件夹，双击 `DeepTutor.exe`。客户端通过网络连接已有的 DeepTutor 服务，Electron 随包提供。

点击最小化会将窗口收进系统托盘。单击 DeepTutor 图标恢复窗口，右键图标可选择 **显示 DeepTutor** 或 **退出 DeepTutor**。图标也可能显示在任务栏右下角的 **^** 菜单里。

## 连接服务器

- **智能默认**会优先尝试上次成功连接的预设地址，再依次尝试 `192.168.1.36:3782`、`192.168.1.88:3782`、`100.97.172.57:3782` 和 `127.0.0.1:3782`。局域网和 Tailscale 地址使用直连。
- 通过 **服务器 → 配置 / 切换服务器**（`Ctrl+Shift+S`）输入自定义地址，选择 **测试连接**，再保存。请填写 Web 前端地址。
- 如果要预配多台电脑，将包内的 `server.example.json` 复制为 `server.json` 并修改内容。首次启动会读取它。之后使用用户目录中的 `connection.json` 记录连接地址。

## 账户与同步

服务端从包含 `/api/settings/client-state` 的这份源码运行，客户端与浏览器登录同一服务器上的同一账号。主题、语言、代码块、侧边栏和阅读器偏好会同步。桌面窗口尺寸和缩放可在桌面客户端之间同步。应用在获得焦点时刷新，前台每 15 秒检查一次，也可通过 **服务器 → 立即同步偏好** 手动刷新。

学习记录、标注、知识库和模型配置直接由所连接的 DeepTutor 服务提供。账户的界面设置保存在服务端 `interface.json`，布局、阅读器和桌面偏好保存在同一设置目录下的 `client_state.json`。

服务端沿用部署时的运行目录和启动方式。例如，在服务器的源码根目录运行以下命令，把路径换成该部署现有的数据目录。

```powershell
deeptutor start --home D:\sourcecode\dt --no-browser --detach
```

## 从源码构建

在 Windows x64 上运行以下命令。

```powershell
cd apps/desktop-client
npm ci
npm test
npm run package
```

`out/DeepTutor-Windows-x64-v<version>-Portable.zip` 是分发包，其中包含 `DeepTutor.exe` 与运行所需的文件。
