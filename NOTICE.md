# MAIL-GPU · 开源说明

本项目按 GPL-3.0 发布，完整许可见 LICENSE。随包提供可修改的源文件。无任何担保。

MAIL-GPU 的 node_agent.py 于 2026-12-18 移植并修改了 [Tongzh-SEU/RackTop](https://github.com/Tongzh-SEU/RackTop) 的 NVIDIA 采集部分。原作者为 Tongzh-SEU 及 RackTop 贡献者，原许可 GPL-3.0。

- 对照源为 [src-tauri/src/collector.rs](https://github.com/Tongzh-SEU/RackTop/blob/main/src-tauri/src/collector.rs)，Git blob SHA 22ac617a4be696933a1e4c0fa0f6859a0f8f8ea4。
- 将 REMOTE_SCRIPT 中的 GPU 字段查询、驱动字段降级逻辑和 parse_gpu_processes 中的 UUID / PID 关联移植为 Python，改用参数数组调用 nvidia-smi。使用 Linux /proc 获取进程身份并增加 pidfd 终止校验。
- 控制端和 Web 界面为单独实现。未包含 RackTop 桌面程序、图标或其他模块。本项目与上游独立。
- [nvitop](https://github.com/XuehaiPan/nvitop) 是可选运行时依赖，未随包分发。FastAPI、Uvicorn、Pydantic 和 OpenSSH 由部署者通过各自的发行渠道安装。

页面和标签页使用用户指定的 [MAIL 原始 Logo](https://github.com/mail-taii/mail-taii.github.io/blob/main/images/logo.png)，图标权利归原权利人所有。
