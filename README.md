# CDG 加密文件传输工具

在亿赛通（CDG）透明加密环境下的内网文件传输工具：把没有解密授权的主机与已授权主机连接起来，双向浏览、推送/拉取文件，并支持把本机密文送到已授权主机解密后回传。

- 当前版本：**1.0.1**（版本号唯一来源：[cdgxfer/__init__.py](cdgxfer/__init__.py)）
- 运行平台：Windows 10/11（界面基于 pywebview + WebView2）
- 打包产物：单文件 `dist/CDGFileTransfer.exe`，运行时不依赖本机 Python

## 背景

亿赛通透明加密的文件，被未授权进程读取时得到的是密文；只有受信的编辑进程（如 `Code.exe`）才能读到明文。本工具利用这一特性：

1. 程序在已授权主机上把自身复制（优先硬链接）成 `Code.exe` 等宿主进程名，由该副本读取文件，从而获得明文；
2. 通过本地回环端口和主进程通信，再把明文经 TCP 传给对端；
3. 反向场景下，接收端把本机密文上传到发送端临时目录，由发送端用宿主进程解密后再回传，明文落在源文件同级的 `<名称>_明文` 目录。

## 功能特性

- **双角色**：发送端（监听端口、审批连接、下发可解密能力）与接收端（主动连接）
- **双向浏览**：本地/远端目录列表、驱动器切换、路径直接输入
- **推送 / 拉取**：支持文件与文件夹，保留目录结构与 mtime，同名文件自动追加 `(1)` 不覆盖
- **一键解密**：接收端勾选本机文件/文件夹 → 发送端临时目录解密 → 明文回传落盘，不可解密文件在本地原样复制
- **连接码**：发送端设置 6 位数字连接码，接收端填对即可免审批直连，填错直接拒绝
- **任务控制**：暂停、继续、取消、清除已完成任务，逐文件失败清单
- **配置管理**：端口、扩展名 ↔ 宿主进程映射、未知扩展名策略均可在界面或 `config.ini` 中维护
- **日志**：滚动日志 `cdgxfer.log`（2 MB × 2），记录连接、审批、传输与异常

## 工作原理

### 宿主进程 helper

- 打包运行时：主进程把自身硬链接/复制为 `<宿主名>`（如 `Code.exe`），以 `--helper --port <端口> --token <令牌>` 启动；
- 源码运行时：复制基础解释器为宿主名后启动 helper 脚本；
- helper 连回主进程的 `127.0.0.1` 回环端口，通过带令牌的「4 字节长度 + JSON」消息完成 `open/read/close`，主进程因此能读到明文；
- 按宿主名缓存 helper，失败自动丢弃重建。

### 传输协议

```
4 字节大端 JSON 长度 | JSON（UTF-8） | 4 字节大端 blob 长度 | blob
```

- 控制消息 blob 长度为 0，文件块放在 blob 中；
- 当前协议版本 `PROTO_VERSION = 2`（版本 2 起支持一键解密）；
- 连接握手 `hello / hello_ok / hello_denied`，发送端在 `hello_ok` 中下发自己的 `decrypt_hosts` 能力清单；
- 默认监听 `0.0.0.0:51234`，单连接会话，明文 TCP，不做 TLS。

## 目录结构

```
CDGParser/
├─ main.py                  程序入口
├─ build.ps1                PyInstaller 一键打包脚本
├─ config.ini               运行配置（首次运行自动生成）
├─ cdgxfer/
│  ├─ __init__.py           版本号
│  ├─ app.py                参数解析与启动流程
│  ├─ config.py             配置加载/保存、Python 解释器探测
│  ├─ helper.py             宿主进程 helper 与进程池
│  ├─ protocol.py           TCP 帧编解码与消息常量
│  ├─ session.py            连接、审批、RPC、读写线程
│  ├─ transfer.py           传输任务队列、一键解密作业
│  ├─ webui.py              pywebview 桥接（窗口、审批、界面 API）
│  ├─ fsutil.py             目录枚举、路径安全拼接、长路径
│  └─ logging_setup.py      滚动日志
├─ design/
│  ├─ transfer-ui.html      界面结构与样式
│  ├─ app.js                界面交互逻辑
│  └─ icon.ico / icon.svg   程序图标
├─ tests/                   单元测试与集成测试（unittest）
├─ tools/cdg_probe.py       亿赛通透明加密探测工具（可单独打包）
├─ docs/superpowers/        设计文档与实现计划
└─ dist/                    打包产物目录
```

## 快速开始

### 直接使用打包版

1. 把 `dist/CDGFileTransfer.exe` 放到目标机器（建议放在有写权限的目录）；
2. 双击运行，首次启动会在同目录生成 `config.ini` 与日志 `cdgxfer.log`；
3. 启动弹窗中选择「发送端」或「接收端」，其余操作在界面内完成。

打包版不需要安装 Python；但系统需具备 **Microsoft Edge WebView2 Runtime**（Windows 10/11 一般已预装）。

### 源码运行

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install pywebview
.\.venv\Scripts\python.exe main.py
```

源码模式需要本机存在 Python 解释器（helper 进程用解释器副本启动），打包版则完全不需要。

### 打包

```powershell
powershell -ExecutionPolicy Bypass -File .\build.ps1
```

脚本会安装/更新 PyInstaller，并以 `--onefile --noconsole` 打包 `main.py`，内嵌 `design/transfer-ui.html` 与 `design/app.js`，产物为 `dist/CDGFileTransfer.exe`。

打包后可用 `CDGFileTransfer.exe --check` 打印版本与配置摘要后退出，便于快速确认部署环境。

## 配置说明

配置文件为程序同目录的 `config.ini`（UTF-8）；不存在时自动生成默认配置，界面保存会重写该文件。

```ini
[general]
port = 51234        ; 监听/连接端口
chunk_kb = 1024     ; 分块大小（KB，64–8192）
log_level = INFO    ; DEBUG / INFO / WARNING / ERROR
code =              ; 发送端连接码（6 位数字，留空时启动自动生成）

[hosts]
; 扩展名 = 宿主进程名（程序会把自身复制成该宿主名来读取）
.java = Code.exe
.c = Code.exe
.h = Code.exe
.cpp = Code.exe

[unknown]
; passthrough = 原样直传（可能是密文）
; fallback    = 用 fallback 指定宿主尝试
; skip        = 拒绝传输并提示
action = passthrough
fallback = Code.exe
```

说明：

- `[hosts]` 只需维护扩展名 → 宿主名，不需要配置任何 exe 路径；
- 端口与 helper 相关改动需重启程序生效；连接码保存后立即生效；
- 接收端模式下设置界面只显示发送端下发的「发送端可解密」只读清单，不能编辑扩展名映射。

## 使用说明

### 发送端（已授权主机）

1. 启动选择「发送端」，程序监听配置端口，标题栏显示本机 IP:端口；
2. 连接菜单可查看/修改「连接码」，写入 `config.ini`；
3. 接收端连接时弹出审批框，需点击「允许」或「拒绝」完成交互；接收端主动取消或超时后弹窗自动关闭；
4. 接收端请求写入本机时会弹出传输确认框，确认目标目录后开始接收；
5. 一键解密的临时目录位于 `%TEMP%\cdgxfer_decrypt\<作业ID>`，受理前会预检剩余空间（不足 200 MB 余量直接拒绝），作业结束立即删除。

### 接收端（无授权主机）

1. 启动选择「接收端」，填写发送端内网 IP、端口与可选连接码；
2. 连接码正确时免审批直连；未填写或发送端未设置时等待发送端确认；
3. 左侧浏览本机、右侧浏览发送端；中间操作条可推送（发送端）或拉取（接收端）；
4. 勾选本机文件/文件夹后点击「一键解密」，明文输出到源项同级的 `<名称>_明文` 目录，目录结构完整保留，不可解密扩展名的文件在本地原样复制。

> 连接、传输、审批等弹窗均需通过显式按钮操作，点击空白处或按 Esc 不会关闭。

## 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

- 集成测试仅在 Windows 下运行，会在临时目录中启动真实的本机回环传输；
- 部分依赖时序的用例（暂停/取消）存在偶发不稳定，不影响核心功能。

## 限制与注意事项

- 仅支持 Windows（界面依赖 WebView2，helper 依赖 Windows 进程命名）；
- 明文 TCP、无 TLS、无鉴权加密，仅限可信内网使用；
- 单会话单连接，不支持断点续传；
- 更换 exe 图标后资源管理器可能仍显示旧图标，需刷新文件夹、重启资源管理器或重启系统清理图标缓存；
- 未在 `[hosts]` 中配置的扩展名按 `[unknown]` 策略处理，默认原样直传。

## 探测工具

`tools/cdg_probe.py`（可打包为 `dist/cdg_probe.exe`）用于在装有亿赛通客户端的机器上探测：

- 哪些宿主进程名能读到明文；
- 每种扩展名应使用哪个宿主进程；
- 受信进程写文件时是否会被重新加密。

只读取样本文件，不改动原文件，临时副本在结束后自动清理。

## 版本管理约定

- 版本号唯一来源为 `cdgxfer/__init__.py` 的 `__version__`；
- 每次功能新增或缺陷修复需递增末位版本号，并同步更新 `design/transfer-ui.html` 中 `#appVersion` 的静态文本，最后重新打包 `dist/CDGFileTransfer.exe`。
