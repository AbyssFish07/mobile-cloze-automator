# 手机强化练习答题助手

一个可离线独立运行的 Windows + Android 本地程序：通过 **常驻 uiautomator2** 读取微信答题页，用 **本地 Ollama** 生成答案，连续完成一套“8 道选词填空 + 2 道虚拟键盘填空”。同时保留命令行和 JSON Lines 接口，出现异常时可以由人工、豆包或其他 AI 接管。

> 主程序是 `程序\phone_cloze_fast.py`。不要再用旧版反复 `adb shell uiautomator dump` 的流程做整套答题；旧脚本仅作为解析核心和兼容入口保留。

## 1. 主要特性

- **常驻设备连接**：u2 核心服务在手机端持续运行，电脑通过 ADB 端口转发和 HTTP 长会话访问。
- **动态坐标**：候选词、空格和输入行均按当前实时控件树定位，不绑定固定单词位置。
- **整套连续运行**：识别开始页、选词题、键盘题、结果页和最终结算页。
- **本地模型约束**：选词答案的 JSON Schema 带当前候选词 `enum`，避免输出不存在的候选词；温度为 0。
- **文章上下文**：前面已经提交通过的句子会作为第 9、10 题的上下文，减少孤立题干造成的误判。
- **模型预热**：连接手机时并行加载模型，后续请求使用 `keep_alive=30m`。
- **失败恢复**：选词题利用锁定正确词和提交反馈排列恢复；键盘题支持两次错误提交、查看标准答案和重填。
- **指定错误自动重跑**：遇到“剩余候选无法覆盖所有空”或“无法生成新的候选词排列”时，复用设备连接并从当前题重跑整套状态机；默认最多重试 3 次，仍失败才终止。
- **中途继续**：能处理选词残留、部分正确的键盘题、已展开的标准答案和当前题号缓存。
- **可接管**：提供单题命令、坐标/文字点击、截图、人工答案文件和持久 JSON Lines 服务。
- **失败留证**：异常时保存现场 XML、PNG 和原因文本，不盲目继续点击。
- **无模型模式**：Ollama 不启动也能依靠页面反馈完成，但速度通常明显更慢。
- **多套全自动跑批**：`持续监控.py` 守护进程按“每套补满目标轮次”自动进出 15 套，进度写入 `强化训练进度.json`；失败自动拉起，全部完成后退出。
- **听力题兜底**：只显示空格、不渲染句子的听力题无法拼题干，改为按提交反馈逐轮试填，直到页面锁定的正确词填满所有空。
- **进度看板**：`打开进度看板.cmd` 以无窗口方式启动本地看板（`http://127.0.0.1:8765/`），实时显示每套轮次与最近日志；关闭用 `关闭进度看板.cmd`。
- **一个入口开箱即用**：根目录 `开始答题.cmd` 会自动检测并安装 Python、安装依赖、打开看板，然后按 `程序/config.json` 把 1～15 套补到目标轮次；目标电脑不需要预装 Python。
- **配置单一入口**：套题范围和目标轮次只改 `程序/config.json`；文件缺失、JSON 写错或字段非法时自动按每套 3 轮兜底。

## 2. 运行条件

- Windows 10/11 电脑，**不需要预装 Python**：首次运行会自动检测，缺失时从国内镜像下载并静默安装 Python 3.10.11（当前用户，无需管理员权限）。
- 首次安装 Python 和依赖时需要联网；之后可离线运行。
- Android 手机，已开启 USB 调试并授权当前电脑；本版本在 vivo V2425A、1260×2800 页面上真机验证。
- 项目内或系统 PATH 中有 ADB。项目已带 `setup_adb.ps1`，可自动准备 Google Platform Tools。
- 使用模型时需要本机 Ollama，默认地址 `http://127.0.0.1:11434`，默认模型 `qwen3.5:9b`。
- 手机停留在当前微信强化练习页面。默认只允许操作包名 `com.tencent.mm`。

不需要 root，不需要 ATX，不需要 AdbKeyboard，也不需要安装桌面投屏控制软件。

**不要运行完整 `python -m uiautomator2 init`。** 真机验证中它会在 vivo 的“外部来源应用”安装页等待 ATX/AdbKeyboard 确认。主程序通过 `u2.connect` 自动推送并启动 `/data/local/tmp/u2.apk` 核心服务，完整 init 不是依赖。

## 3. 安装与启动

### 双击使用

1. 手机用数据线连接电脑，打开 USB 调试，并在手机弹窗中允许本电脑。
2. 手机打开“听力随身练”，停在任务首页（能看到 1～15 套的列表）。
3. 双击项目根目录的 `开始答题.cmd`。
4. 首次运行会自动检测并安装 Python（没有时从华为云/阿里云镜像下载 3.10.11，失败再回退官方源），然后创建 `程序\.venv`、安装依赖并准备 ADB；不需要手动运行安装脚本，需要联网，请耐心等待。
5. 脚本自动启动进度看板（`http://127.0.0.1:8765/`），然后自动定位第 1～15 套，把每套的“累计完成轮次”补到目标值（默认 4 轮，可在 `程序/config.json` 修改）。
6. 看板显示全部完成后，按任意键关闭窗口。中途中断可直接重新双击，程序会按 `强化训练进度.json` 续跑。

`开始答题.cmd` 会先检查手机是否已连接、已授权；没有手机时直接给出中文提示，不会反复重试。没有启动 Ollama 时自动切换到无模型模式（更慢，但不需要模型）。

安装脚本会把 pip 用户默认源设为清华镜像 `https://pypi.tuna.tsinghua.edu.cn/simple`，并在本次安装中显式使用该镜像，避免国外源下载过慢或环境变量指向其他镜像。

其他入口都在 `程序` 目录中：

| 文件 | 用途 |
|---|---|
| `单套答题.cmd` | 手动单套模式：完成当前一套后按任意键继续下一套，`q/Q` 退出 |
| `识别本题.cmd` | 读取当前题并调用模型给出答案，不点击 |
| `自动填写本题.cmd` | 填写并提交当前题 |
| `无模型自动答题.cmd` | 不调用 Ollama，连续完成当前一套 |
| `持续监控运行.cmd` | 与根目录 `开始答题.cmd` 等价，便于在程序目录内调试 |
| `打开进度看板.cmd` / `关闭进度看板.cmd` | 无窗口启停本地进度看板（`http://127.0.0.1:8765/`） |
| `AI接管服务.cmd` | 启动常驻 stdin/stdout JSON Lines 控制服务 |
| `运行测试.cmd` | 运行离线回归测试 |
| `测试GKD快照.cmd` | 使用旧版兼容入口解析真实 GKD 快照 |

多套自动跑批的细节（套题定位、返回路径、进度文件、续跑与恢复策略）见第 4 节。

### 命令行使用

下面所有命令都假设已经在 `程序` 目录中，并且运行过安装脚本或 `开始答题.cmd`（首次运行会自动安装）：

```powershell
# 连续完成当前一套，模型预热与设备连接并行
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set

# 当前是开始页时允许点击“开始”
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set --start

# 最多处理 3 题，便于测试
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set --max-questions 3

# 指定残留错误最多自动重跑 3 次；0 表示禁用自动重跑
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set --retries 3

# 完全不使用 Ollama
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set --no-model --keyboard-mode reveal

# 模型答错后停止，而不是自动排列恢复
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set --recovery stop

# 只识别；加 --solve 会调用模型，但不会点击
.\.venv\Scripts\python.exe .\phone_cloze_fast.py inspect
.\.venv\Scripts\python.exe .\phone_cloze_fast.py inspect --solve

# 当前题由模型填写并提交
.\.venv\Scripts\python.exe .\phone_cloze_fast.py fill --submit

# 当前题使用人工答案，按空格顺序排列
.\.venv\Scripts\python.exe .\phone_cloze_fast.py fill --answers word1 word2 --submit

# 使用其他本地模型或指定设备
.\.venv\Scripts\python.exe .\phone_cloze_fast.py set --model qwen3.5:9b --device 设备序列号

# 保存截图、按文字点击、按当前屏幕像素点击
.\.venv\Scripts\python.exe .\phone_cloze_fast.py screenshot .\debug\current.png
.\.venv\Scripts\python.exe .\phone_cloze_fast.py click-text 提交
.\.venv\Scripts\python.exe .\phone_cloze_fast.py tap 930 2649
```

### 人工答案文件

`set --answers-file answers.json` 可按题号提供答案。JSON 的题号可以写字符串，程序会转换成整数：

```json
{
  "1": ["clothing", "industry", "attack", "serious", "environmental", "consequences"],
  "9": ["environmental", "impact"],
  "10": ["options", "volumes"]
}
```

这只示例答案格式，不代表其他套题的答案。未提供的题号仍由模型和页面恢复逻辑处理。中途已有残留时，程序优先保证页面状态一致，不会把残缺题干直接交给模型。

## 4. 多套跑批：`phone_cloze_campaign.py`

`phone_cloze_fast.py` 负责“把一套 10 题做完”，`phone_cloze_campaign.py` 负责外层调度：**自动找到第 1～15 套，把每套的“累计完成轮次”补到目标值（默认 4 轮，由 `程序/config.json` 决定）**。它不重写答题逻辑，而是在同一台设备上复用 `AutoRunner.run_set_with_retries` 完成一轮，自己只做导航与核验。

### 它做什么

1. 在任务首页滑动定位目标套题（卡片标题形如 `11-2026年秋季全国高校大学英语听力学习大赛`，前缀序号即套号），点卡片进入套题详情。
2. 在详情页点“强化练习”，进入说明页，读取页面上的“累计完成轮次”，与目标比较。
3. 未达标就点“开始”跑完一轮；跑完后在结算页点“返回”，回到说明页**重新读一次轮次**。
4. 只有当页面轮次比上一轮**严格增加**时才记录进度；没增加就立即停止，不把“没结算成功”误记为完成。
5. 该套达标后逐级返回任务首页，继续下一套。

### 页面与导航约定

- 外层页面分三种：`home`（任务首页）、`detail`（套题详情，底部有“强化练习”按钮）、`entry`（说明页，有“累计完成轮次”和“开始”）；内部题目页仍复用 `selection / keyboard / result / complete` 判定，并优先相信内层页面，避免把说明页里缓存的首页控件误当成当前首页。
- 首页只渲染可见卡片，所以定位套题是“先滑到顶 → 从前向后扫最多 40 屏 → 没找到就回顶部再扫一遍”，覆盖列表首尾相邻的情况。
- 滑动区间固定在屏幕高度的 52%→82%，因为起点落在顶部横幅时会被系统当成点击，滑动会失败。

### 进度文件 `强化训练进度.json`

断点续跑的唯一依据，写入采用“临时文件 + 原子替换”，中途中断不会留下半截 JSON：

```json
{
  "version": 1,
  "current_set": 13,
  "sets": {
    "1": {"rounds": 3, "complete": true, "verified_at": "2026-12-07T18:38:58"},
    "13": {"rounds": 1, "complete": false, "verified_at": "2026-12-07T19:20:11"}
  },
  "updated_at": "2026-12-07T19:20:11"
}
```

- `current_set` 记录“当前正在处理哪一套”。启动时若该字段非空，会优先回到这一套续跑，并根据实时页面判断当前停在首页 / 详情页 / 说明页 / 答题中，分别走不同恢复路径。
- 已经 `complete: true` 且轮次达标的套题会直接跳过。想重做某一套，删掉对应条目；想全部重来，删掉整个文件。
- 每记录到实际进展就清除 `last_error`，避免进度看板一直显示早已跨过的旧异常。
- 如果启动时正停在答题页却没有任何套号记录，程序会拒绝继续——无法安全判断这是第几套，宁可停下也不乱点。

### 前台被抢占时的恢复

vivo 的上滑面板、系统弹窗等会抢走前台焦点。这里的策略是**最多两次系统返回键，且只在确认前台不是微信时按**；两次后仍不在微信，就用 `monkey -p com.tencent.mm -c android.intent.category.LAUNCHER 1` 把微信拉回前台，仍失败才停止。这样不会像早先那样连按返回把小程序一路退回手机桌面。

### 命令行

```powershell
# 按 程序/config.json 的配置跑（与 持续监控运行.cmd 的行为一致）
.\.venv\Scripts\python.exe .\phone_cloze_campaign.py

# 只做第 5 套和第 7~9 套，每套 1 轮
.\.venv\Scripts\python.exe .\phone_cloze_campaign.py --sets 5,7-9 --target-rounds 1

# 把第 3 套补到 4 轮
.\.venv\Scripts\python.exe .\phone_cloze_campaign.py --sets 3 --target-rounds 4

# 使用独立的进度文件，不动原来的记录
.\.venv\Scripts\python.exe .\phone_cloze_campaign.py --progress .\另一个进度.json
```

| 参数 | 默认 | 说明 |
|---|---|---|
| `--sets` | `config.json` 的 `sets`（当前 `1-15`；配置不可用时 `1-15`） | 套题范围，支持 `1-15`、`1,3,5`、`1-3,7,9-10` |
| `--target-rounds` | `config.json` 的 `target_rounds`（当前 `4`；配置不可用时 `3`） | 每套的目标累计轮次 |
| `--progress` | `强化训练进度.json` | 进度文件路径 |
| `--retries` | `3` | 单轮内可重试错误的重跑次数，透传给 `run_set_with_retries` |
| `--max-questions` | `10` | 单轮最多题数 |
| `--recovery` | `brute` | 选词答错后的恢复方式，可选 `stop` |
| `--keyboard-mode` | `model` | 键盘题答题方式，可选 `reveal`（直接看标准答案） |
| `--no-model` | 关闭 | 完全不调用 Ollama，靠提交反馈求解，慢但不需要模型 |
| `--no-warm` | 关闭 | 不在连接阶段预热模型 |
| `--adb` / `--serial` | 自动 | 指定 ADB 路径与设备序列号，单设备可省略 |
| `--ollama` / `--model` / `--model-timeout` | 本机默认 | 模型地址、模型名、请求超时 |

退出码：`0` 表示目标全部达成；`2` 表示中途停止（进度已保留、现场已保存到 `debug/`、原因写入 `last_error`）；`130` 表示用户按 Ctrl+C 中断，可直接重跑续上。

### 与其它脚本的关系

- `持续监控.py`：在 `phone_cloze_campaign.py` 外面再加一层守护——启动前检查 ADB 设备与 Ollama（不可用时自动改用 `--no-model`），子进程跑 campaign、输出同时写入 `运行日志.txt`、失败后回微信并退避重启（默认最多 40 次），全部完成才退出；检测到无手机时直接退出码 `3`，不会空转。**日常使用双击根目录 `开始答题.cmd` 即可；只想手动跑一次批就用 campaign 本体。**
- `进度看板.py`：只读 `强化训练进度.json`，campaign 每次写盘后 3 秒内就会反映到页面，不需要另外通知。

守护入口的常用参数：`--serial 设备序列号`（只有一台手机时省略）、`--max-restarts 40`、`--no-model`；套题范围与目标轮次默认读 `程序/config.json`，一般不用在命令行重复指定。

### 已知限制

- 依赖首页卡片的“序号-标题”格式（正则 `^\s*(\d{1,2})-`）。小程序若改了标题格式或换页样式，需要同步调整。
- 一次只应运行一个 campaign 实例、一台手机、一个进度文件；同时开两个控制器会互相抢点击。
- 只允许操作 `com.tencent.mm`；检测到其它前台会先尝试恢复，恢复不了就停止，不会盲点。
- 轮次完全以页面显示为准。若某轮实际已结算但页面显示未更新，程序会判定“未增加”并停止，此时看一眼说明页数值再重跑即可。

## 5. 工作流程

### 选词填空

1. 从当前控件树拼接题干，把空槽转换为 `____`，读取候选词和实时坐标。
2. 模型按空位顺序输出答案；JSON 约束限制在当前候选词内，本地再映射为唯一候选编号。
3. 每点击一个候选词后重新读取控件树，再点击下一个，避免题干变高导致旧坐标失效。
4. 提交后检查结果：题号变化、结果页、结算页或“全部答对”都视为成功。
5. 如果未通过，进入恢复：
   - 区分不可点击的锁定正确词和仍可编辑的答案。
   - 清空未确定答案，并确认控件树已变为空；点击被动画吞掉时会重新读取位置并重试。
   - 每个槽位点击后都确认实际填入值，漏点会补填，不提交不完整组合。
   - 只排除程序自己完整提交过的组合，或明确已经失败的模型组合。

### 虚拟键盘填空

1. 按阅读顺序拼接同一题干容器中的文本和①②空位，读取下方输入行实时坐标。
2. 模型生成答案时会附带本套前面已通过的句子；只有确认通过的句子才进入上下文。
3. 每个输入行执行“点击 → 等键盘 → 批量字母点击 → 完成 → 等键盘关闭”。一个单词的字母合并为一次 ADB shell，避免每字母启动一次电脑进程。
4. 如果模型未通过：
   - 第一次错误后已有答案入口就直接查看；没有则再提交一次。
   - “点击查看答案”使用 ADB 原生触摸；未展开时重新读取位置并重试。
   - 逐空点击“重填”，输入标准答案，再次提交。
5. 支持部分正确状态：题干剩余空位数可以小于输入行总数；已展开的标准答案会在中途继续时直接使用。

### 状态与安全边界

- 默认拒绝在非微信包名上点击。
- 不主动切换应用、旋转屏幕或改变缩放。
- 页面不能识别、数量不一致、答案不能唯一映射或多次操作未生效时停止。
- `debug/takeover_时间戳.{xml,png,txt}` 保存异常现场。
- 当前版本不转写音频；需要音频才能理解的选词题只能借助模型猜测和页面反馈恢复。

## 6. AI 或其他程序接管

### 启动持久服务

```powershell
.\.venv\Scripts\python.exe .\phone_cloze_fast.py serve
```

启动成功后 stdout 先输出：

```json
{"ok":true,"ready":true}
```

之后 **stdin 每行一个请求 JSON，stdout 每行一个响应 JSON**。日志只写 stderr，避免污染协议。服务复用同一个 `FastDevice`，不会像重复启动 CLI 那样每次重新连接手机。

请求可带任意 `id`，响应会原样返回。支持的动作：

| action | 关键参数 | 说明 |
|---|---|---|
| `inspect` | `nodes: true/false` | 读取当前页面；`nodes=true` 时包含可见控件 |
| `fill` | `answers: [...]`, `submit: true/false` | 填写当前题；不传 answers 则按启动配置使用模型/恢复 |
| `click_text` | `text: "提交"` | 按当前可见文字点击 |
| `tap` | `x`, `y` | 点击当前微信页面像素坐标 |
| `screenshot` | `output: "debug/control.png"` | 保存截图并返回绝对路径 |
| `auto_set` | `start`, `max_questions`, `answers_by_number`, `warm`, `retries` | 在当前设备会话内连续完成一套；`retries` 默认 3 |
| `stop` | 无 | 正常停止服务 |

简单协议测试：

```powershell
@'
{"id":1,"action":"inspect"}
{"id":2,"action":"click_text","text":"提交"}
{"id":3,"action":"stop"}
'@ | .\.venv\Scripts\python.exe .\phone_cloze_fast.py serve
```

持续接管时不要用一次性管道，而应让控制进程保持 stdin 打开。Python 控制器的基本结构：

```python
import json
import subprocess

p = subprocess.Popen(
    [r".venv\Scripts\python.exe", "phone_cloze_fast.py", "serve"],
    stdin=subprocess.PIPE,
    stdout=subprocess.PIPE,
    stderr=None,  # 日志直接显示；若导入 PIPE，必须持续读取，避免管道阻塞
    text=True,
    encoding="utf-8",
    bufsize=1,
)
print(p.stdout.readline().strip())  # ready

def call(action, **params):
    request = {"id": 1, "action": action, **params}
    p.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
    p.stdin.flush()
    return json.loads(p.stdout.readline())

page = call("inspect")
# 在这里让更强的 AI 根据 page 决定下一步。
result = call("click_text", text="提交")
call("stop")
```

错误响应包含 `ok:false`、`error`，并尽量附带 `debug.xml` 和 `debug.screenshot`。接管前应先 `inspect`，不要根据旧截图或旧坐标连续点击。

## 7. 性能与理论下限

### 实测基础耗时

在当前电脑、手机和 USB 连接上测得：

- 旧式一次 `adb shell uiautomator dump` 约 2.851 秒，另有 XML 读取开销。
- u2 热读取通常约 0.15～0.25 秒；端口转发后的多次读取约 0.147～0.195 秒。
- 首次建立 u2 连接约 3.5 秒，整套只发生一次；持久 `serve` 可继续复用。
- 单次 RPC 点击约 0.16～0.18 秒。
- 用户报告的本地模型：冷启动约 10.53 秒，热模型通常约 0.6～0.8 秒；程序会把模型预热与设备连接并行。
- 加入同文章上下文后，一次 `options / volumes` 键盘题请求实测 0.866 秒并返回正确答案。

### 真机答题参考

- 模型一次答对的选词题：多次实测约 **2.86～4.16 秒/题**。
- 已知页面标准答案、部分正确状态下重填键盘题并进入结算：实测 **4.39 秒**。
- 模型答错、查看标准答案再回填的键盘题：最终整套验收中为 **9.79～10.56 秒/题**。
- 排列恢复耗时不固定，取决于剩余未确定词数量、需要几轮提交，以及页面是否吞掉点击。

**最终版本无中断整套验收：10/10，97.774 秒，`set_complete: true`。** 本次共读取控件树 362 次、计数点击 204 次；只有第 2、7 道选词题由模型直接答对，其余 6 道进入排列恢复，第 9、10 题也都查看了标准答案。这是小模型多次答错情况下的真实完整成绩，不是理想最短成绩。

### 理论估算

在不答错、模型已加载、页面不吞点击的理想条件下，整套时间近似为：

- 首次连接约 3.5 秒；模型预热与其并行。
- 8 道选词题按实测直接答对约 3.6～4.2 秒/题估算。
- 2 道键盘题按模型生成、两次输入、提交和页面跳转估算。
- 再计入结果页与下一题切换时间。

据此，**热模型且全部直接答对的理论目标约为 35～45 秒/套**；冷模型增加约 10 秒。它是基于分项实测的外推目标，不是保证值。模型答错、清空/点击重试、答案展开和排列恢复都会增加实际时间。

速度提升最大的来源不是让模型少输出几个字，而是：

1. 用常驻 u2 取代每空约 3 秒的 ADB dump。
2. 复用 HTTP 会话和设备连接。
3. 模型预热与连接并行，模型保持常驻。
4. 单词字母批量输入。
5. 用页面反馈恢复，避免错误后由人工从头操作。

## 8. 测试

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m py_compile .\phone_cloze_agent.py .\phone_cloze_fast.py
```

当前离线回归共 24 项，覆盖：

- 真实 GKD 快照和实时风格 XML。
- 跨控件题干、连续空位、重复/非法候选答案。
- 说明页缓存与真正结算页的区分。
- 键盘题题干、输入行、标准答案、坐标回退。
- 第一空正确、第二空待订正的部分正确状态。
- 两类指定候选错误重跑成功、三次重试上限，以及其他错误不触发重试。
- 多套跑批的套号解析（`1-15`、`1,3,5`、`1-3,7,9-10`）、首页卡片识别、“累计完成轮次”的两种控件结构、进度落盘与续跑判断。

JSON Lines 服务已做 `inspect → stop` 端到端测试。真机验证还覆盖了模型非法输出拦截、选词恢复、清空重试、键盘标准答案重填及结算。

## 9. 文件结构

根目录只放两个给人看的文件，其余都在子目录里：

```text
开始答题.cmd              唯一入口：自动安装、自动开看板、按 config.json 跑完全部套题
使用教程.txt              三步式简明使用说明
程序/                     全部代码、依赖、工具和运行数据
  config.json             唯一配置：套题范围、每套目标轮次
  settings.py             读取 config.json，供各脚本共用
  安装依赖.cmd            检测/下载 Python、创建 .venv、安装依赖、准备 ADB（支持 auto 参数静默安装）
  phone_cloze_fast.py     快速版主程序：设备、整套状态机、恢复、CLI、JSON 服务
  phone_cloze_agent.py    题干/候选词解析、Ollama 客户端、旧版兼容入口
  phone_cloze_campaign.py 多套跑批：定位套题、进出说明页、核验累计轮次、进度续跑
  持续监控.py             守护进程：设备/模型检查、拉起 campaign、日志落盘、失败退避重启
  进度看板.py             本地进度看板（8765 端口，内嵌单页，无需联网）
  清除运行日志.cmd        逐项确认后清空运行日志、删除进度、清空 debug 现场文件
  单套答题.cmd            单套入口：任意键下一套，q/Q 退出
  持续监控运行.cmd        与根目录 开始答题.cmd 等价的调试入口
  打开进度看板.cmd        无窗口启动看板并打开浏览器
  关闭进度看板.cmd        停止后台看板服务
  识别本题.cmd            只读识别入口
  自动填写本题.cmd        单题填写入口
  无模型自动答题.cmd      无 Ollama 模式
  AI接管服务.cmd          持久 JSON Lines 服务
  运行测试.cmd            回归测试入口
  测试GKD快照.cmd         用旧版兼容入口解析真实快照
  requirements.txt        Python 直接依赖
  setup_adb.ps1           准备 Google ADB
  tests/                  离线单元测试
  samples/                真实 GKD 测试样本
  强化训练进度.json       campaign 生成的进度记录（运行后生成）
  运行日志.txt            守护进程写入的运行日志（运行后生成）
  debug/                  异常现场与控制截图（运行后生成）
  .tools/                 本地 ADB（不入库，复制文件夹时保留）
  .venv/                  本地 Python 环境（不入库，复制文件夹时保留）
docs/
  README.md               本程序文档
  答题教学.md             人工答题与自动使用教程
```

`phone_cloze_agent.py` 的旧 CLI 仍可用于 GKD 快照和兼容流程，但整套高速运行请统一使用 `phone_cloze_fast.py`。

## 10. 常见问题

- **找不到设备/unauthorized/offline**：检查数据线与 USB 调试授权；必要时撤销旧授权后重新连接。多设备时用 `--device`。
- **u2 连接失败**：保持手机解锁和屏幕亮起后重试。不要先执行完整 init，也不要安装不必要的 ATX/AdbKeyboard。
- **Ollama 无法连接**：启动 Ollama，确认 `ollama list` 有模型；或者使用 `--no-model`。
- **模型答案错误**：程序会自动恢复。可以换更强的本地模型，或用 `--answers-file`、JSON 服务让其他 AI 提供答案。
- **页面找不到提交/下一题**：先等待动画结束，再 `inspect`。不要用旧坐标盲点；异常截图和 XML 在 `debug`。
- **端口或会话异常**：停止所有正在控制手机的程序后重开。不要同时运行两个控制器。
- **想允许非微信页面**：仅有 `--allow-other-apps` 可以解除包名限制，但不建议在当前答题流程使用。
