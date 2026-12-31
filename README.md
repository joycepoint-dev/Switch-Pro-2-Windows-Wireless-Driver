# Switch Pro 2 Windows 无线驱动

专为 **Nintendo Switch 2 Pro Controller** (`VID 0x057E / PID 0x2069`) 打造的 Windows 蓝牙低功耗 (BLE) 无线驱动工具。

由于 Switch 2 手柄使用任天堂私有 BLE GATT 协议（不支持标准蓝牙 HID / SMP 配对），本程序直接通过 WinRT BLE 接口与手柄通信，并通过 **ViGEmBus** 虚拟成标准 **Xbox 360 (XInput)** 或 **DualShock 4（含原生六轴陀螺仪）** 手柄，同时内置 **Cemuhook DSU 体感服务器**，开箱兼容 Steam、PC 游戏以及 Cemu / Ryujinx / Yuzu / Dolphin 等模拟器。

## 核心特性

- **原生 BLE 无线直连与一键回连**：
  - 支持 **Sync 配对模式**：自动执行任天堂私有 `0x15` 蓝牙配对协议写入本机 MAC，下次按手柄任意键即可秒连。
  - 支持 **无损直连模式**：也可直接连接已配对 Switch 2 主机的手柄而不覆盖原有主机配对记录。
  - 自动启用 Windows 11 `BluetoothLEPreferredConnectionParameters.throughput_optimized` 降低蓝牙延迟。
  - 最多同时支持 **4 台 Pro 2 手柄**，自动分配 P1–P4 玩家指示灯。
- **双模式虚拟手柄输出 (ViGEmBus)**：
  - **Xbox 360 (XInput)**：绝大多数 PC/Steam 游戏即插即用。
  - **DualShock 4 (Extended Report)**：原生输出六轴陀螺仪、加速度计与触摸板点击。
- **Pro 2 专属硬件完整支持**：
  - 自动读取手柄 SPI Flash 出厂/用户摇杆校准数据 + 可调摇杆死区。
  - **GL / GR 背键、C 键、截图键、Home 键** 全部可自由重映射（支持映射为 L3/R3、任意手柄按键、DS4 触摸板、系统截屏 `Win+PrtSc`、Xbox Game Bar、Steam 大屏幕模式）。
  - **双向 HD 震动反馈**：将游戏震动实时转换为双侧 LRA 线性马达 HD 震动，支持 0%–150% 强度调节及一键测试震动。
  - **实时状态与可视化面板**：电量百分比 & 电池电压 (mV) & 充电状态、蓝牙回报率 (Hz)、温度、耳机插入检测、实时按键/摇杆/陀螺仪波形监视器。
  - **一键 2 秒陀螺仪零偏校准**，按手柄 MAC 独立持久化保存。
- **内置 Cemuhook DSU 体感服务器** (`127.0.0.1:26760`)：即使在 Xbox 360 模式下，模拟器仍可直接获取六轴体感数据。
- **系统托盘后台静默运行** + **无界面 CLI 模式**。

## 快速使用

### 1. 前置条件
- Windows 10 / 11（带蓝牙 4.0+ BLE 适配器，推荐 Windows 11 以获得低延迟 BLE 参数支持）。
- 已安装 [ViGEmBus 驱动](https://github.com/nefarius/ViGEmBus/releases)（本机已检测就绪）。

### 2. 启动驱动
- **单文件 EXE 模式（最简单，免 Python 环境）**：前往 [Releases 页面](https://github.com/joycepoint-dev/Switch-Pro-2-Windows-Wireless-Driver/releases/latest) 下载 `SwitchPro2Driver.exe`，直接双击即可运行（可单独复制到任意目录，配置文件 `config.json` 会自动生成在 EXE 同目录）。
- **自行打包单文件 EXE**：运行 `powershell -ExecutionPolicy Bypass -File .\build_exe.ps1`。
- **源码图形界面模式**：双击 [start.bat](start.bat)，或在终端运行：
  ```powershell
  .\.venv\Scripts\python.exe -m pro2_driver
  ```
- **命令行无界面模式**：双击 [start_cli.bat](start_cli.bat)，或运行：
  ```powershell
  .\.venv\Scripts\python.exe -m pro2_driver --cli --mode xbox360 --abxy xbox
  ```

### 3. 连接手柄（重要！）
> **注意：请勿在 Windows 系统“蓝牙和其他设备”设置里手动配对 Switch 2 手柄！** Windows 默认会发起标准 SMP 配对，手柄会立即拒绝并断开。

1. 打开本驱动，确保右上角显示 **蓝牙: OK**、**ViGEmBus: OK** 且处于扫描状态。
2. **首次配对**：长按 Pro 2 手柄顶部 **Sync 同步键** 直到底部指示灯流水闪烁，驱动会自动发现、连接、写入本机 MAC、点亮 P1 指示灯并发出任天堂官方连接提示震动。
3. **后续使用**：下次直接按手柄 **Home 或任意按键** 唤醒手柄，驱动会在 1–2 秒内自动回连！

## 配置文件
所有设置自动保存在项目根目录的 `config.json` 中（模式、ABXY 布局、GL/GR/C 映射、摇杆死区、震动强度、各手柄陀螺仪零偏校准值等）。

## 运行测试
```powershell
.\.venv\Scripts\pytest.exe -v
```

## 开源致谢
协议实现参考了社区 Switch 2 蓝牙逆向与开源驱动项目：`ndeadly/switch2_controller_research`、`TheFrano/joycon2cpp`、`CareyScott/switch2controllerpc`、`Nohzockt/Switch2-Controllers`。
