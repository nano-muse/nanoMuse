# 这台机器上的实验实例：方案与干跑执行单

**这里面的事一件都没做。** 这是把实验实例放到这台机器上的纸面版本。没有建过目录，
没有 clone 过，没有起过进程，日常安装也没有被碰过。

这份纸的最后一句是重点：它等一个人说「行」，在那之前什么都不会发生。

## 会建出什么

```
~/nanomuse-lab/
  code/                     实验自己的 clone
    .git/                   自己的对象库和历史
    nanomuse/               运行时，自己那一份
  data/                     实验的数据目录（data_dir）
    config.toml             实验的配置
    vault.enc               实验的保险库
    vault.key               实验的密钥
    memory.db               实验的记忆
    goals.db
    reminders.db
    triggers.db
    scheduled-deliveries.db
    audit.jsonl             实验的审计日志
    sessions/               实验的对话
    threads/
    contacts/
    skills/
    agents/
    lab.json                解锁开关，解锁之后才有
    server_token            实验自己的 server 令牌
    app-settings.json       实验的模型、连接器、MCP 服务器
  workspace/                实验的工作区
  run/                      pid 文件和日志
    lab.pid
    lab.log
```

实验根和日常实例的数据目录是平级的，不在它底下，所以两个一眼能看出是两个东西。

## clone 从哪来

`origin`，也就是个人 fork：`git@github.com:yilin990/nanoMuse.git`。

不是 `upstream`（`nano-muse/nanoMuse`），这样实验带着 fork 有的提交，不带 upstream
有的提交。clone 下来之后两个远端都配上：`origin` 指向 fork，`upstream` 之后补上，
实验想取 upstream 的历史时能取。日常那个检出两个都不碰。

clone 用完整 clone，不用浅 clone：实验的分支要能带得走东西，浅 clone 的分支没有
历史，推不出去。

**clone 的依赖。** 实验要自己的虚拟环境，在 `~/nanomuse-lab/code/.venv` 里
`uv venv` 出来的，这样实验的包是实验的。装依赖是执行单的一部分，不是这一轮的
一部分。

## 端口和令牌

| | 日常实例 | 实验实例 |
|---|---|---|
| 端口 | 8787 | **8788** |
| 令牌 | `~/.nanomuse/server_token` | `~/nanomuse-lab/data/server_token` |
| 监听 | 127.0.0.1 | 127.0.0.1 |

令牌是 server 起来的时候生成到数据目录里的，不是从哪儿抄来的。实验只听回环，
网络上的东西够不着它。

端口写在实验的 `config.toml` 的 `[server]` 段里。选 8788 是因为 8787 是日常那个，
两个不能撞；安装里别的都不在 8788 上。

## 环境变量

两个变量，总是一起：

```
NANOMUSE_DATA_DIR=/Users/you/nanomuse-lab/data
NANOMUSE_CONFIG=/Users/you/nanomuse-lab/data/config.toml
```

两个都要。只设 `NANOMUSE_DATA_DIR` 的话，实验会找到 `~/.nanomuse/config.toml`，
那里面写着日常的数据目录，实验最后就会去读写日常安装的文件。启动器要么两个都设，
要么一个都不设；只给一个的环境，边界会拒绝。

日常实例自己的变量不继承。`NANOMUSE_OPERATOR_URL` 和 `NANOMUSE_OPERATOR_TOKEN`
是桌面外壳的手，实验不拿：实验在有人给它自己的一套之前没有手。

## 配置

`~/nanomuse-lab/data/config.toml`，由执行单写出来，不是从日常那份抄的：

```toml
data_dir = "/Users/you/nanomuse-lab/data"

[agent]
workspace = "/Users/you/nanomuse-lab/workspace"

[server]
port = 8788
host = "127.0.0.1"
auth = true

[sentinel]
mode = "ask"
```

**里面每一条路径都指向实验内部。** 边界在实验启动前把每一条都查一遍，文件不合
规矩就拒绝：`data_dir`、`agent.workspace`、`agent.extra_roots`、
`sentinel.audit_file` 和 `skills.dir`。

`sentinel.mode` 从 `ask` 起步，和日常实例一样。解锁实验不改这个文件。解锁改的是
实验的开关。

**模型。** 实验的 `config.toml` 按日常那份的方式写模型和 API key。key 从环境变量
读，不写进文件，而且实验的 key 是它自己的。**这份纸不配 key**：没有模型的实验
还是实验，把日常实例的凭据粘进去的实验不是。

## 日志和 pid

`nanomuse serve` 往标准输出和标准错误写。启动器把两者都重定向进
`~/nanomuse-lab/run/lab.log`，追加写，重启不会把上一轮的输出丢掉。

实验 server 的 pid 写进 `~/nanomuse-lab/run/lab.pid`。启动器在 server 起来之后
写它。`nanomuse lab lock` 不停任何东西：停是另外一件事，要明确地做，而且它读
pid 文件来找进程。

日常实例的 `logs/` 目录不会有任何东西被写进去。

## 会读到什么，逐项核对

这部分要紧，所以每一项分开查。「日常」指 `~/.nanomuse`。

| 什么 | 实验去哪里找 | 会碰到日常的吗 |
|---|---|---|
| 记忆 | `~/nanomuse-lab/data/memory.db` | **不会。** 是另一个文件。实验的 `memory.db` 从空的开始，日常那份永远不会被打开。 |
| 目标、提醒、触发器 | 实验自己的 `goals.db`、`reminders.db`、`triggers.db` | **不会。** 同样的道理。 |
| 保险库 | `~/nanomuse-lab/data/vault.enc` 和 `vault.key` | **不会。** `vault_file` 是数据目录的属性，不是设置项，配置文件改不了它。实验的保险库是另一个文件、另一把钥匙。 |
| 对话 | `~/nanomuse-lab/data/sessions` 和 `threads` | **不会。** 实验自己的目录，日常的会话不会被复制过去。 |
| 工作区 | `~/nanomuse-lab/workspace` | **不会。** 在实验的配置里显式写死。不留默认值，因为默认值是「当前目录里有 workspace 就用它」，而桌面外壳起运行时用的当前目录是家目录。放着不管，实验就会写进日常的工作区。 |
| 审计日志 | `~/nanomuse-lab/data/audit.jsonl` | **不会。** 默认跟着数据目录，配置也没有把它指到别处。 |
| 技能 | `~/nanomuse-lab/data/skills` | **不会。** 日常安装的技能不在实验的路径上。 |
| 联系人 | `~/nanomuse-lab/data/contacts` | **不会。** |
| 模型凭据 | 实验自己的环境变量 | **不会。** 不是日常那份。 |
| 日常的配置 | 不读 | **不会。** `NANOMUSE_CONFIG` 指的是实验自己的文件。 |

**反过来也一样。** 日常实例不会被这一切改掉：它的数据目录不会被写，它的配置
不会被实验读，它的会话不会被碰，实验自己的文件全在它外面。

**有两道检查在后面托着。** 实验的边界拒绝日常数据目录里的任何路径和家目录里的
任何路径，不管开关怎么说。配置检查拒绝点名了日常数据目录、日常工作区、家目录
里的额外根目录或者日常审计日志的文件。

## 回去的路

**删什么。** `~/nanomuse-lab`，只删这一个。里面是：带自己 `.git` 的 clone、带
实验的记忆的实验数据目录、实验的保险库和钥匙、实验的对话、实验的工作区和实验
的日志。

**不删什么。** `~/.nanomuse` 不在实验根底下，所以删实验碰不到它。日常安装自己
的 clone、自己的数据、自己的工作区和自己那个 server 全都在外面。

**这件事删不掉的。** 实验那条分支，如果上面有要紧的东西，得在删 clone 之前推到
fork 去。从没推过的分支只存在于那块盘上。执行单在 clone 之前就把这件事说清楚，
免得以后变成意外。

**回去的路有两条，是两件事。** `nanomuse lab lock` 只把解锁撤掉，别的不动；删掉
实验根是全扔。执行单两件都不做。

## 风险清单

**1. 解锁那条规矩会挡住这个实验。** 上一轮的规矩：实验只有在能扔掉的地方才能
解锁，也就是今天说的临时目录。`~/nanomuse-lab` 不是，所以
`nanomuse lab unlock --lab-root ~/nanomuse-lab` 会被拒，退出码非 0，并且说清
为什么。

这不是一个可以悄悄绕过去的疏漏。它需要二选一：

- **一个开关。** `--allow-non-temporary`，不给就拒，而且它会说明这个实验不在临时
  目录里。默认值仍然是安全的那个。
- **换一条规矩。** 条件变成「一个人明确指名的目录」，临时目录检查变成默认，
  而不是规则本身。

开关是小改动，而且默认值保持安全。**这份纸不替他定，它在问。**

**2. clone 是整份仓库的副本。** 它占磁盘，而且代码从此有两个地方。实验的分支和
日常的分支会分叉，哪次改动在哪个分支上，只有那个人知道。

**3. 实验要自己的虚拟环境。** 第二个 `uv venv`，第二套包，第二个要升级的地方。
没有它，实验就会跑在日常那个环境上，而这正是整个设计要避免的事。

**4. 模型 key 要单独安排。** 实验不能用日常实例的 key，也不该用。在有 key 之前，
实验能跑，但不跟模型说话。

**5. 实验的端口会被占。** 8788 是因为今天空着。别的什么东西占了它，实验的 server
起来时会说，换配置里的端口就行。

**6. 桌面外壳不知道实验的存在。** 外壳用自己的环境起运行时。实验由自己的命令起，
不经桌面 app，所以实验没有手，也没有手机连接。这正是本意，但也意味着实验从
GUI 里够不着。

**7. 实验第一次跑，是这些边界第一次对着真进程受检验。** 到目前为止全是看代码说
了什么。实验里第一次 `nanomuse serve`，是运行时、Sentinel 和工具第一次在这些
边界里面跑。

## 执行单

这一节里的事一件都没跑过。每一步写清做什么、写什么、怎么撤。

| # | 步骤 | 命令 | 写在哪 | 怎么撤 |
|---|---|---|---|---|
| 1 | 建根 | `mkdir -p ~/nanomuse-lab/{code,data,workspace,run}` | 四个空目录 | `rm -rf ~/nanomuse-lab` |
| 2 | clone | `git clone git@github.com:yilin990/nanoMuse.git ~/nanomuse-lab/code` | clone | `rm -rf ~/nanomuse-lab/code` |
| 3 | 配 upstream | `git -C ~/nanomuse-lab/code remote add upstream https://github.com/nano-muse/nanoMuse.git` | clone 配置里一行 | `rm -rf ~/nanomuse-lab/code` |
| 4 | 虚拟环境 | `cd ~/nanomuse-lab/code && uv venv && uv pip install -e ".[dev]"` | `~/nanomuse-lab/code/.venv` | `rm -rf ~/nanomuse-lab/code` |
| 5 | 配置 | 按上面写 `~/nanomuse-lab/data/config.toml` | 一个文件 | `rm ~/nanomuse-lab/data/config.toml` |
| 6 | 检查 | `nanomuse lab status --lab-root ~/nanomuse-lab` | 什么都不写 | 没什么要撤 |
| 7 | 环境检查 | `NANOMUSE_DATA_DIR=... NANOMUSE_CONFIG=... nanomuse lab status --lab-root ~/nanomuse-lab` | 什么都不写 | 没什么要撤 |
| 8 | 解锁 | **被风险 1 那条规矩挡住**，见上面 | `data/lab.json` | `nanomuse lab lock` |
| 9 | server | `NANOMUSE_DATA_DIR=... NANOMUSE_CONFIG=... nanomuse serve`，输出重定向进 `run/lab.log` | 实验的数据、日志、pid | 停进程，`rm -rf ~/nanomuse-lab` |
| 10 | 模型 | 给实验安排一个 key | 环境变量，不是文件 | 取消这个变量 |

**第 1 到第 7 步没有危险**：空目录、一个 clone、一个虚拟环境、一个配置文件，
还有两条只打印东西的命令。第 8 步要风险 1 那个决定。第 9 步起进程，这份纸不做。
第 10 步要 key，这份纸没有。

## 现在等谁

**这份纸现在等一个决定：建 `~/nanomuse-lab`，把 fork clone 进去，什么都不起。**

也就是：

- `mkdir -p ~/nanomuse-lab/{code,data,workspace,run}`
- `git clone git@github.com:yilin990/nanoMuse.git ~/nanomuse-lab/code`
- upstream 远端、虚拟环境和配置文件

**不起进程，不开端口，不解锁，日常安装不读不写。**

风险 1 要同时有答复，因为第 8 步在答复之前是挡着的。

上面这些一条都没执行。实验根不存在，clone 没有做，`~/.nanomuse` 和原来一模一样。
