# 在自己的网络里运行中继

默认中继是 `cloud.nanomuse.cn`。它终结 TLS，并且在不关闭相应开关的情况下，会保存
[privacy.md](privacy.md) 里描述的账号记录与会话同步。自己运行中继，就是自己来持有这些数据。
把中继放在私有网络里（Tailscale、WireGuard、家里的局域网），设备之间的 hub 流量也就离开了公网。

怎么运行中继见 [self-hosting.md](self-hosting.md)。这一页说的是怎么把它放进私有网络，以及怎么让各个运行时指向它。

## 适用范围

中继地址是运行时的设置。它从 `config.toml` 的 `[cloud].base_url` 读取，或从环境变量
`NANOMUSE_CLOUD_BASE_URL` 读取，所以凡是能配置的运行时都能改：电脑上的 `nanomuse serve`、
Docker 镜像，以及 dsh 插件（中继地址是插件的 `config.baseURL`）。手机在自己的应用里跑运行时，
设置里没有中继地址这一项，所以自建中继先服务电脑和网页控制台。把地址开放给手机是另一件事。

## 1. 在私有地址上启动中继

```sh
git clone https://github.com/nano-muse/nanoMuse.git && cd nanoMuse
sh scripts/self-host.sh --local --bind "$(tailscale ip -4)"
```

`--bind` 把这个端口发布在那一个地址上，并打印要交给运行时的 `PUBLIC_BASE`。没有域名时中继走
明文 HTTP，在 tailnet 里没有问题，流量不会离开这个网络。

保存好 `cloud/.env` 里的 `CLOUD_SECRET` 和脚本打印的管理员令牌，它们是"这套中继属于你"的凭据。

## 2. 让运行时指向它

```toml
[cloud]
base_url = "http://100.64.0.5:8787"   # 脚本打印的 PUBLIC_BASE
```

```sh
NANOMUSE_CLOUD_BASE_URL="http://100.64.0.5:8787" nanomuse serve
```

每台电脑都这样做。填了这个地址的运行时不会再连 `cloud.nanomuse.cn`。

## 3. 确认设备在你自己的中继上相遇

1. 用同一个账号在两个运行时上登录。`CODE_SENDER=log` 时验证码在日志里：
   `cd cloud && docker compose logs relay`。
2. 每台设备会向 `/v1/hub` 开一条出站 WebSocket。日志里会记下设备类型和设备 id 的前几位，
   应该能看到两条连接。
3. 让一台设备去另一台上做一件小事。请求由你的中继转发，答复沿着同两条连接回来。

如果没有任何反应，按这个顺序查：从第二台设备的网络执行 `curl http://<PUBLIC_BASE>/healthz`，
再看中继日志，最后确认两台设备显示的是同一个打码后的账号提示。

## 4. 决定中继保存什么

自己运行的中继仍然是中继。下面这些是运营者侧的设置，说明见 [cloud/README.md](../cloud/README.md)：

| 设置 | 作用 |
|---|---|
| `RECORD_TURNS` | `1` 保存中继答复过的每个回合，含截图与图片；`0` 完全不存 |
| `RECORD_KEEP_DAYS` | 记录保留多久 |
| `IMPROVE_DEFAULT` | 新账号的"帮助改进 nanoMuse 的模型"开关默认值 |
| `MEDIA_MAX_GB` | 图片与短片的存储上限 |

使用者在"设置，数据控制"里保留自己的开关；运营者决定默认值与上限。家用中继设
`RECORD_TURNS=0` 时，完全不保存对话内容。

## 5. 还有哪些数据会离开设备

- **模型**。除非 `[llm]` 也指向你自己控制的提供方，模型请求会发给它指定的提供方。
- **更新检查**。每天一次。`[server] update_check = false` 可以关掉。

## 再往前一步

hub 就是中继上的 `/v1/hub`：一条在同一账号的设备之间转发帧的 WebSocket。把它换成直连
（tailnet 点对点、SSH 隧道、文件邮箱）要改两侧，中继侧的 `cloud/nanomuse_cloud/hub.py`
和设备侧的 `nanomuse/hub/client.py`。`nanomuse/sync/` 下的会话同步是另一条链路，可以单独替换。
在直连出现之前，把中继放在 tailnet 上，是"让 hub 离开公网"这件事里最小的改动。

## 放在反向代理后面

中继自己只说 HTTP，TLS 交给前面的代理，这是常见的部署方式。代理终止 TLS 时，hub 有两点要注意：

- **升级头。** hub 是 WebSocket。代理如果不转发 `Upgrade` 和 `Connection`，每条 hub 连接都会
  变成一次失败握手，看起来像客户端的问题。nginx 里一个 location 就够：

  ```nginx
  location /v1/hub {
      proxy_pass http://127.0.0.1:8000;
      proxy_http_version 1.1;
      proxy_set_header Upgrade $http_upgrade;
      proxy_set_header Connection "upgrade";
      proxy_read_timeout 3600s;
  }
  ```

- **转发出去的协议。** 中继按它看到的请求拼绝对地址。在 TLS 终止后面它看到的是 `http`，于是吐出
  `http://` 链接，浏览器会按混合内容拦住。把协议也转发下去，或者显式设置对外地址，控制台和
  OAuth 回调才会留在 `https` 上。

只从 tailnet 访问的中继两条都不需要：代理的存在是为了让某个地址可达，而 tailnet 地址本来就可达。
