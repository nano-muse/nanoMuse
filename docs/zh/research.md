# 研究

**nanoMuse Team**

如何构建高效的个人智能体，可靠地完成跨应用、跨设备的复杂任务，并持续从经验中学习？

## RQ1：GUI 与工具协同 {#rq1-hybrid-gui-and-tool-use}

智能体应如何选择和协调 GUI 操作、CLI 命令与 MCP 工具，以完成复杂任务？

### MAS-Bench

ACL 2026

评测结合 GUI 操作、API、深链接与可复用捷径的手机智能体。

[论文](https://aclanthology.org/2026.acl-long.316/) · [项目](https://pengxiang-zhao.github.io/MAS-Bench/)

## RQ2：记忆与长程上下文 {#rq2-memory-and-long-horizon-context}

智能体应如何在长程任务中记忆、压缩和复用上下文？

### MemGUI-Bench

ACM MM 2026

评测手机 GUI 任务中跨步骤、跨应用和多次尝试的记忆能力。

[论文](https://arxiv.org/abs/2602.06075) · [项目](https://memgui-bench.github.io/) · [代码](https://github.com/lgy0404/MemGUI-Bench)

### MemGUI-Agent

arXiv 2026

在长程手机任务中管理上下文，保留任务进度与界面信息。

[论文](https://arxiv.org/abs/2606.19926) · [项目](https://memgui-agent.github.io/) · [代码](https://github.com/kwai/MemGUI-Agent)

## RQ3：递归自我改进 {#rq3-recursive-self-improvement}

智能体能否在没有人工标注的情况下，从自身探索和反馈中改进？

### LearnAct

ACL 2026

从少量演示中提取和检索操作知识，帮助智能体使用陌生应用。

[论文](https://aclanthology.org/2026.findings-acl.1491/) · [项目](https://lgy0404.github.io/LearnAct/) · [离线代码](https://github.com/lgy0404/LearnAct)

### MobileForge

AAAI 2027

通过应用交互与分层反馈适配手机 GUI 智能体，无需人工标注任务或演示。

[论文](https://arxiv.org/abs/2606.19930) · [项目](https://mobile-forge.github.io/) · [代码](https://github.com/kwai/MobileForge)

## 基础平台与综述 {#foundation}

### nanoMuse

arXiv 2026

面向手机、电脑和网页的开源个人智能体。

[论文](https://arxiv.org/abs/2610.08699) · [项目](https://nanomuse.cn/) · [代码](https://github.com/nano-muse/nanoMuse)

### 手机 GUI 智能体综述 {#phone-gui-agent-survey}

TMLR 2025

梳理手机 GUI 智能体的方法、数据集与评测基准。

[论文](https://arxiv.org/abs/2504.19838) · [资料库](https://github.com/PhoneLLM/Awesome-LLM-Powered-Phone-GUI-Agents)
