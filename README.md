# 自动输入账号密码 (v3)

## v3 新增:日志 + 自检 + Real 模式

v2 报告"账号能输、密码输不进去,Notepad 里也一样,剪贴板也不行"——这种情况很可能是输入路径上某个环节出问题,光改代码盲调没用,所以加了:

1. **`Real (VK+扫描码)` 模式**(新默认):同时设 `wVk` 和 `wScan`,**不带** `KEYEVENTF_UNICODE` 或 `KEYEVENTF_SCANCODE` flag,这是最接近物理键盘的输入方式,几乎所有 Windows app 都接收(包括 Notepad / 浏览器 / 老式登录器 / 大多数游戏)
2. **`自检` 按钮**:不读输入框,直接输 `selftest123` + Tab + `abc456` + Enter。**先用这个测**,排除"密码没解析到"等问题
3. **日志按钮 + `autofill.log`**:每个字符的 VK 编码、Shift 状态、SendInput 返回值都记录在脚本同目录的 `autofill.log`。如果还有问题,把这个文件发我看
4. **明确等 Tab keyup**:`wait_key_released(VK_TAB)` 确保 Tab 物理松开后再输密码

## 排查流程(请按这个顺序)

1. **打开 Notepad**,把光标放到里面
2. 启动 `start-debug.bat`(带控制台,出错能看到)
3. 模式选 **`自动 (推荐)`**(等价于 Real)
4. **点 "自检"** 按钮 → 切回 Notepad → 等 5 秒
5. 看 Notepad 里出现了什么:
   - **完整出现 `selftest123\tabc456` + 换行** → 输入引擎正常,问题在解析/流程。继续步骤 6
   - **只有 `selftest123`** → SendInput 第二次发送被某个东西吃掉了
   - **完全没动静** → SendInput 被 UIPI 阻断或被安全软件拦截 → 点顶部"以管理员重启"再来
6. 如果自检 OK,再用正常的 `开始输入`,粘 `2759045689----fasdf458`
7. 不管成不成,**点 "日志" 按钮**打开 `autofill.log`,把内容发我

`autofill.log` 里能看到:

```
type_real start: len=8 delay=15ms
  [0] real '2' vk=0x32 shift=False sent=2
  [1] real '7' vk=0x37 shift=False sent=2
  ...
type_real done: total_sent=16
press_key vk=0x09 mode=real
do_type: Tab pressed, slept 150ms
type_real start: len=8 delay=15ms     ← 这一行如果没出现, 说明压根没走到密码; 如果出现了 total_sent>0 但 Notepad 里没字符, 就是被吞了
```

## 文件

| 文件 | 说明 |
| --- | --- |
| `autofill.py` | 主程序 |
| `start.bat` | 静默启动 |
| `start-debug.bat` | 调试启动 (带控制台 + 不消失) |
| `autofill.log` | 运行日志 (排查必看) |

## 输入模式

| 模式 | 原理 | 适用场景 |
|---|---|---|
| **自动 (推荐)** | 同 Real | 默认选这个 |
| **Real (VK+扫描码)** | 同时设 `wVk` 和 `wScan`,不带 UNICODE/SCANCODE flag | 最接近物理键盘,**最高兼容性** |
| Unicode | `KEYEVENTF_UNICODE`,走 WM_CHAR | 现代 app,免疫输入法 |
| 纯扫描码 | `KEYEVENTF_SCANCODE`,wVk=0 | 部分游戏 |
| 剪贴板 | Ctrl+V 粘贴 | 备选;v2 反馈不可靠,已从默认链路移除 |

## 选项

| 选项 | 默认 | 说明 |
|---|---|---|
| 输入后按 Enter | ✓ | |
| 5 秒倒计时 | ✓ | |
| F3 全局热键 | ✓ | `RegisterHotKey` 注册;失败时状态栏会报警 |
| 字符间隔 | 8ms | 丢字时调大到 20–30 |
| Tab 后等待 | 150ms | 密码框慢时调大到 300–500 |

## 管理员权限

未提升时顶部会显示黄色警告条 + "以管理员重启" 按钮。**输入到管理员级 app(游戏启动器、安装程序、UAC 提升窗口)必须自己也以管理员运行**,Windows UIPI 强制隔离。

## 注意

- 仅 Windows
- 必须先把光标放到目标输入框
- 银行客户端的密码控件用钩子级保护,无法模拟输入
- 远程桌面 / 虚拟机里的输入框,必须先切进 RDP/VM 窗口再操作

