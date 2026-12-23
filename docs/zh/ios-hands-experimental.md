# iPhone 屏幕操作（实验性） {#iphone-hands-experimental}

开启 **iPhone 屏幕操作（实验性）** 后，nanoMuse 可以通过本机的 Appium WebDriverAgent（WDA）查看和操作其他 App。

> 受 iOS 沙盒限制，普通 App Store 应用不能直接在其他 App 中模拟触控。和其他本地 iOS 自动化方案一样，这项功能需要通过 USB 在 iPhone 上启动 WebDriverAgent，再通过本机回环 VPN 连接。

## 安全限制 {#safety-boundaries}

- **需要手动开启**：默认关闭，入口在「设置 → 动手操作屏幕 → iPhone 屏幕操作（实验性）」。关闭时，模型无法使用 `iphone_hands` 工具。
- **受保护的操作**在交互模式下需要明确确认。免打扰模式遇到付款、下单、删除，或不能确定用途的微信控件时，会停止该步骤，不弹出提示。本机对话中，目标已核实的导航、搜索和普通文本输入可以继续。如果点击后未收到响应，不会自动重复可能已经生效的点击。

## 内部测试配置 {#quick-setup-for-internal-testing}

1. **在 iPhone 上开启开发者模式和界面自动化**
   - 打开「设置 → 隐私与安全性 → 开发者模式」，按提示重新启动设备。
   - 打开「设置 → 开发者 → 启用 UI 自动化」。
2. **安装本机回环 VPN**
   - 安装 **LocalDevVPN**，或配置回环规则，将 `10.7.0.1` 指回本机。这样即使拔掉 USB 线，iPhone 上的 App 也能访问本机的 `8100` 端口。
3. **在 Mac 上启动 WebDriverAgent**

   通过 USB 连接 iPhone。在 nanoMuse 仓库根目录下执行以下命令，把 `YOUR_APPLE_TEAM_ID` 换成你的 Apple 开发者团队 ID。

   ```bash
   git clone --depth 1 https://github.com/appium/WebDriverAgent.git ~/WebDriverAgent
   WDA_DIR=~/WebDriverAgent TEAM_ID=YOUR_APPLE_TEAM_ID bash scripts/ios-hands-setup.sh
   ```
4. **在 nanoMuse iOS 中开启**
   - 打开「nanoMuse → 设置 → 动手操作屏幕」。
   - 开启 **iPhone 屏幕操作（实验性）**。
   - 核对服务地址（使用本机回环 VPN 时为 `http://10.7.0.1:8100`，也可使用 Mac 或 iPhone 的局域网中继地址），轻点「测试连接」。
   - 显示「已连接」、iOS 版本和以点为单位的屏幕尺寸后，可以在对话里试试：「帮我打开系统设置看下当前连的 Wi-Fi 名称」。

## 支持的 `iphone_hands` 操作 {#supported-iphone-hands-actions}

`screenshot`、`ui_tree`、`active_app`、`tap`、`double_tap`、`long_press`、`swipe`、`type`、`press_button`（`home` / `volume_up` / `volume_down`）、`launch_app`、`activate_app`、`wait`。
