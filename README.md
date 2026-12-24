# J-Link RTT 调试上位机

RTTView 是 Windows x64 桌面工具，可通过 USB J-Link 读取目标固件的 SEGGER RTT 日志，并向下行通道发送文本或二进制数据。

## 启动和连接

1. 安装 [SEGGER J-Link Software and Documentation Pack](https://www.segger.com/downloads/jlink/)，将 J-Link 通过 USB 接入电脑，连接目标板并给目标板供电。
2. 双击 `dist/RTTView.exe`。程序会自动查找已安装的 `JLink_x64.dll`。自定义安装位置可点击「选择 DLL」。
3. 选择探针和目标芯片。输入芯片型号的任意一部分，再从下拉列表选择完整型号。默认使用 SWD 和 4000 kHz，连接不稳定时可降低速率。
4. 启用了 RTT 的目标固件运行后，点击「连接」。RTT 地址留空时自动查找。查找超时时，可从当前固件的链接 MAP 文件中获取 `_SEGGER_RTT` 的地址并填入，例如 `0x20000000`。连接成功后，配置保存到 `%LOCALAPPDATA%\RTTView\settings.json`。

## 数据收发

- 「接收」显示当前上行通道的数据，可切换 UTF-8 或 HEX。字节计数按连接会话累计。切换通道或清空时清除显示，保留本次连接的计数。接收区最多保留最近 64 KiB。
- 「发送」可选择下行通道。UTF-8 发送默认追加 LF，可按固件协议改为 CR、CRLF 或无行尾。HEX 可输入 `01 FF 0A`，字节按原样写入。点击「发送」或按 Ctrl+Enter。
- 发送结果显示写入目标 RTT 缓冲区的实际字节数。发生超时时，先核对已写入字节数和目标响应，再决定如何补发。
- 目标须由固件初始化 RTT。下行发送需要目标固件配置并读取对应通道。若探针被占用，先关闭正在使用该探针的 IDE 调试会话或 RTT 工具，再刷新探针并连接。[SEGGER RTT 说明](https://kb.segger.com/RTT)

## 从源码运行和打包

源码运行及打包使用 Windows x64 Python 3.14。便携 EXE 已内置 Python 运行时。

```powershell
python -m pip install -r requirements.txt
python rttview.py
```

```powershell
python -m pip install -r requirements-build.txt
.\build.ps1
```

打包输出为 `dist/RTTView.exe`。将该文件复制到安装了 SEGGER 软件包的 Windows x64 电脑即可启动。

## 验证

```powershell
python -m unittest discover -s tests -v
```

实机验收时，使用已知会输出日志且能响应下行消息的固件。检查上行日志、下行响应、断开重连和拔出 USB 后的连接状态。如果固件提供 Shell，可发送一条已知查询命令核对回包。
