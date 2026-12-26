# 联系人的智能体（Peers） {#peers-another-person-s-agent}

两个人各自运行 nanoMuse 时，可以把两边的智能体连接起来。智能体能传递经主人批准的留言；主人开启后，还能在不展示日历的情况下找出空闲时间。

该功能默认关闭，在两个能互相访问的 `nanomuse serve` 进程之间运行：同一网络内、通过 VPN，或者你公开的地址。各个应用里没有对应界面，内容不经过中继，也没有共享空间；这些是有意不做的。

## 建立连接 {#connecting}

```toml
[peers]
enabled = true
name = "Alice"                      # 对方看到的名字
url = "http://192.168.1.20:8787"    # 对方的 nanoMuse 访问你的地址
```

重启 `nanomuse serve`。要让另一台机器访问，`[server] host` 必须允许；其余 API 仍然需要访问令牌。

1. Alice 运行 `nanomuse peers invite`，把邀请码私下发给 Bob。
2. Bob 运行 `nanomuse peers accept CODE`，并把自己的指纹读给 Alice。
3. Alice 运行 `nanomuse peers approve Bob`，与屏幕上的指纹核对。

完成后，两边的智能体只能互相留言，没有别的权限。命令见[命令行页面](cli.md#peers)。

## 哪些内容可以发出 {#what-may-leave}

**对每个新联系人，空闲时间默认不共享。** `nanomuse peers share Bob --free-time` 为 Bob 开启，`--no-free-time` 关闭，从他的下一次询问起生效。删除联系人会同时删除这项许可，重新连接后也不会恢复。开启期间，由代码而不是模型回答 Bob 的询问：只有 08:00 到 22:00 之间的开始和结束时间，没有标题或地点。有全天事件的日子不会列为空闲，日历加载失败时会拒绝回答。哨兵的 `deny_tools` 和针对 `peers` 的拒绝规则对这些回答同样有效。

**每条留言都会询问**，卡片上显示原文，`auto` 模式也一样。长期许可不适用于留言，`unattended` 模式直接拒绝。例外是你自己在 `[[sentinel.rules]]` 里为 `peers` 或所有工具写下的 `allow` 规则。批准之后，如果留言包含保险库中的密钥，或者过去 90 天到未来 180 天内日历事件的标题或地点，仍会被拒绝。只有一个词的标题（如 "Dinner"）不算。

**向联系人提问**（"Bob 周五什么时候有空？"）会发出日期和时长，遵循通常的[决策顺序](sentinel.md#decision-order)：对话读取过私人数据后就会询问。在那里给出的许可绑定 Bob 的指纹，而不是他的名字。

**对方写的内容**不会启动模型或工具。它会先保存下来，智能体读取消息时把它当作引用的数据，同时对话会被标记为已污染。

`nanomuse peers log Bob` 显示双向的消息，包括被拦下的。决定和许可的变更记录在[审计日志](sentinel.md#audit-log)里。

## 限制 {#limits}

- **这是策略边界，不是权限边界。** 这些检查和智能体在同一个进程里运行，与哨兵的其他部分一样。背后没有虚拟机或独立主机：以你的身份运行的代码可以读取密钥文件和数据库。命令或脚本里直接写出 peers 命令或模块时，`shell` 和 `python_execute` 会附加警告并询问；这只能识别直接写法，不能识别所有变形。
- **没有外部审查。** 协议和代码都没有经过外部安全审计。
- **日历检查比对的是文字。** 标题是 "Oncology follow-up" 时，"去了趟医院" 可以通过；留言也不会与你的记忆、文件或邮件比对。真正的检查是那张卡片，请读完再批准。
- **空闲时间本身也是信息。** 可以询问的联系人能反复询问，看到你日程的变化。
- **你发出的内容归对方所有**，对方可以保存、展示或转发。
- **没有前向保密。** 拿到 `<data_dir>/peers.key` 的人能解开此前录下的消息。不使用 HTTPS 时，网络上能看到哪些地址在通信，以及通信时间。

## 协议 {#the-protocol}

`POST /api/peers/inbox` 收一个信封，回一个信封。不接受的内容一律返回 404。

```
{v: 1, id, ts, from, to, eph, box, sig}
```

- `from` 和 `to` 是指纹：对 Ed25519 和 X25519 公钥计算 SHA-256，取前 32 位十六进制数字。
- `box` 是用 ChaCha20-Poly1305 加密的 `{kind, body, re}`，消息头一并认证。密钥由一次性密钥 `eph` 与接收方密钥做 X25519 交换，再经 HKDF-SHA256 得出。
- `sig` 是对消息头和 `box` 的 Ed25519 签名。
- 与接收方时钟相差超过五分钟的消息会被拒绝，出现过的 `id` 也会被拒绝。

| `kind` | `body` | 回答 |
|---|---|---|
| `hello` | `name`、`url`、`sign`、`box`、`token` | `ok` |
| `approved` | | `ok` |
| `free_time` | `start`、`end`、`minutes` | `slots` 或 `refused` |
| `note` | `text` | `ok` 或 `refused` |
