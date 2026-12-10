# iPhone Hands (Experimental)

nanoMuse iOS includes an optional, clean-room **iPhone Hands (Experimental)** prototype (`NanoMuseIOSHands.swift`) that lets the agent inspect and operate other apps on your iPhone using the standard open-source **W3C WebDriver / Appium WebDriverAgent (WDA)** HTTP protocol.

> Note: Apple's iOS sandbox prevents a standard App Store app from directly injecting touches into other apps. Like standalone iOS automation setups, this feature relies on an on-device WebDriverAgent runner started over USB and reached through a local loopback VPN.

## Safety Boundaries

- **Opt-in only**: Disabled by default (`Settings -> Hands -> iPhone Hands (Experimental)`). When disabled, the `iphone_hands` tool is not exposed to the model.
- **Mandatory payment & destructive confirmation**: Taps or text inputs involving payment, ordering, checkout (`支付 / 付款 / 拼单 / 提交订单 / 立即购买 / pay / checkout`), shopping-app bottom action bars without a safe label, dedicated payment apps, or account/data deletion **always** prompt for explicit on-device confirmation — even when the Safety Level is set to Unattended.

## Quick Setup for Internal Testing

1. **Enable Developer Mode & UI Automation on your iPhone**
   - `Settings -> Privacy & Security -> Developer Mode` -> **On** (reboot if prompted).
   - `Settings -> Developer -> Enable UI Automation` -> **On**.
2. **Install a local loopback VPN**
   - Install **LocalDevVPN** (free on App Store) or configure a loopback rule routing `10.7.0.1` back to the device so apps on the iPhone can reach port `8100` on localhost even without staying tethered to USB.
3. **Start open-source WebDriverAgent once from your Mac**
   ```bash
   git clone --depth 1 https://github.com/appium/WebDriverAgent.git ~/WebDriverAgent
   WDA_DIR=~/WebDriverAgent TEAM_ID=<YOUR_APPLE_TEAM_ID> bash scripts/ios-hands-setup.sh
   ```
4. **Enable in nanoMuse iOS**
   - Open `nanoMuse -> Settings -> Hands`.
   - Toggle **iPhone Hands (Experimental)** on.
   - Verify the endpoint (`http://10.7.0.1:8100` for loopback VPN, or your Mac/iPhone LAN relay URL) and tap **Test connection**.
   - Once **Connected** appears with your iOS version and screen size in points, try asking in chat: *"帮我打开系统设置看下当前连的 Wi-Fi 名称"*.

## Supported `iphone_hands` Actions

`screenshot`, `ui_tree`, `active_app`, `tap`, `double_tap`, `long_press`, `swipe`, `type`, `press_button` (`home` / `volume_up` / `volume_down`), `launch_app`, `activate_app`, `wait`.
