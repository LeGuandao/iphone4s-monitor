# AI 额度聚合监控 / Quota Monitor

> 为 **iPhone 4s（iOS 6.1.3 Safari）** 打造的零依赖、只读 AI 额度桌搭面板。
> 轻量分享版：一个 Python 标准库后端 + 一个纯 ES5 前端，可直接抽离成独立小项目。

**English quick view:** A zero-dependency, read-only AI quota dashboard designed for
iPhone 4s / iOS 6.1.3 Safari. Run `python3 server.py --demo`, open the printed LAN URL
on the phone, then use "Add to Home Screen". Live mode aggregates `agy usage --json`,
`magpie quota --json` and `magpie usage --csv today`; alternatively feed your own JSON
with `--json-file`. Three 480x300 swipeable UI concepts, 100% ES5, no build step.

## 项目亮点

- **iOS 6.1.3 原生兼容**：`index.html` 为 100% ES5 + XHR + 经典盒模型，不使用
  Grid / Flexbox / CSS 变量 / `fetch` / `const` / `let` / 箭头函数，适配
  iPhone 4s 的 WebKit 536.26。
- **3 套 480×300 横滑桌搭 UI**：A「博朗实体硬件」、B「iOS 6 拟物」、C「瑞士极简」，
  左右滑动切换，三屏共用同一份 `/api/quota` 数据。
- **零第三方依赖**：后端只用 Python 标准库，图标 `/icon.png` 由纯 Python 动态生成。
- **三种数据源**：本机 `agy` + `magpie` 实时读取、自定义 JSON 文件、内置演示数据。
- **隐私优先**：只读聚合额度与用量，不输出 API Key、provider key、session ID、
  本地用户名或路径。
- **为分享而生**：一条命令进入 `--demo`，没有 CLI、没有账号也能看到完整逼真效果。

## 10 秒 `--demo` 零依赖试跑

```bash
cd apps/quota-monitor
python3 server.py --demo
```

终端会打印当前数据源模式和可访问 URL，例如：

```text
Quota Monitor 1.0.0
Data source mode: demo
Local URL: http://127.0.0.1:18490/
LAN URL: http://192.168.x.x:18490/
```

打开本机地址即可看到完整示例：Gemini / Claude 周期额度、OpenCode Go 三个窗口、
Runtoken 余额、今日 Tokens / Calls / 费用 / 缓存命中 4 项 KPI、Top 3 模型和
24 小时堆叠柱状图。`/api/quota` 顶层会带 `"demo": true`，便于状态识别。

Windows 一键后台启动：

```powershell
.\start_monitor.ps1 -Demo
# 停止
.\stop_monitor.ps1
```

## 三种数据源

### 1. `live`：本机 `agy` + `magpie`

```bash
python3 server.py
```

启动器会按以下顺序探测可执行文件：

1. 命令行参数：`--agy-bin` / `--magpie-bin`
2. 环境变量：`QUOTA_MONITOR_AGY_BIN` / `QUOTA_MONITOR_MAGPIE_BIN`
3. `shutil.which("agy")` / `shutil.which("magpie")`
4. 常见安装位置（使用环境变量跨用户展开，不写死任何用户名）：
   - Windows：`%LOCALAPPDATA%\agy\bin\agy.exe`、
     `%LOCALAPPDATA%\Programs\magpie\magpie.com` 等
   - macOS / Linux：`~/.local/bin`、`/usr/local/bin`、`/opt/homebrew/bin` 等

也可以显式指定：

```bash
python3 server.py --agy-bin /path/to/agy --magpie-bin /path/to/magpie
```

实时模式会并发执行三条只读命令，并带 60 秒内存缓存：

- `agy usage --json` -> Gemini / Claude & GPT 的 Weekly 与 5h 剩余额度
- `magpie quota --json` -> OpenCode Go 窗口与 Runtoken 余额
- `magpie usage --csv today` -> 今日 Tokens / Calls / 费用 / 缓存命中、Top 3 模型、24h 分段

如果既没有找到 `agy`，也没有找到 `magpie`，且没有指定 `--json-file`，服务会自动
回退到 `demo` 模式。`/health` 会明确给出：

```json
{"status":"ok","mode":"demo","demo":true,"source_ok":true,
 "fallback":true,"reason":"agy_and_magpie_not_found"}
```

### 2. `json-file`：用你自己的脚本驱动

```bash
python3 server.py --json-file ./quota.json
```

或：

```bash
QUOTA_MONITOR_JSON_FILE=./quota.json python3 server.py
```

服务会在每次 `/api/quota` 请求时重新读取该文件，适合让任意语言、任意数据源
（自建网关、其他订阅、手工样例）输出一份 JSON 来驱动面板。文件读取失败时
HTTP 仍返回 200，但 `agy` / `magpie` / `usage_today` 会标记 `ok: false`，
并带 `source_error`（例如 `json_file_not_found`、`json_file_invalid_json`）。

#### `/api/quota` JSON Schema 示例

下面是一份完整、可直接作为 `--json-file` 输入的最小示例。数字与重置时间仅作演示：

```json
{
  "fetched_at_epoch": 1796649600,
  "fetched_at_iso": "2026-12-07T13:00:00Z",
  "fetched_at_local": "21:00:00",
  "agy": {
    "ok": true,
    "error": null,
    "groups": [
      {
        "name": "Gemini Models",
        "buckets": [
          {
            "window": "weekly",
            "remaining_pct": 62.4,
            "reset_time": "2026-12-09T17:12:00Z"
          },
          {
            "window": "5h",
            "remaining_pct": 88.0,
            "reset_time": "2026-12-07T16:12:00Z"
          }
        ]
      },
      {
        "name": "Claude and GPT models",
        "buckets": [
          {
            "window": "weekly",
            "remaining_pct": 41.7,
            "reset_time": "2026-12-12T21:00:00Z"
          },
          {
            "window": "5h",
            "remaining_pct": 100.0,
            "reset_time": "1970-01-01T00:00:00Z"
          }
        ]
      }
    ]
  },
  "magpie": {
    "ok": true,
    "error": null,
    "opencode_go": {
      "name": "OpenCode Go",
      "windows": [
        {
          "name": "5 hours",
          "remaining": 76,
          "used": 24,
          "resets_at": "2026-12-07T15:15:00Z"
        },
        {
          "name": "7 days",
          "remaining": 54,
          "used": 46,
          "resets_at": "2026-12-11T15:00:00Z"
        },
        {
          "name": "Month",
          "remaining": 33,
          "used": 67,
          "resets_at": "2026-12-24T15:00:00Z"
        }
      ]
    },
    "balances": [
      {
        "provider": "codex-runtoken",
        "name": "codex-runtoken",
        "balance": "$42.80"
      }
    ]
  },
  "usage_today": {
    "ok": true,
    "error": null,
    "summary": {
      "total_tokens": 18734512,
      "total_tokens_str": "1873.5万",
      "input_tokens": 2845120,
      "output_tokens": 1236480,
      "cache_read_tokens": 14652912,
      "calls": 1284,
      "cost_usd": 47.83,
      "cost_str": "$47.83",
      "cache_hit_pct": 83.74
    },
    "top_models": [
      {
        "model": "gemini-4-neon",
        "cost_usd": 16.35,
        "cost_str": "$16.35",
        "pct": 34.2,
        "calls": 439,
        "tokens": 6403000,
        "tokens_str": "640.3万"
      }
    ],
    "hourly": [
      {
        "hour": 0,
        "cost": 0.41,
        "segs": [0.15, 0.11, 0.09, 0.06]
      }
    ]
  },
  "cached": false,
  "cache_age_sec": 0.0,
  "cooldown_active": false,
  "demo": false,
  "data_source": "json-file"
}
```

字段约定：

- `agy.groups[].buckets[].remaining_pct`：`0` 到 `100` 的剩余百分比。
- `magpie.opencode_go.windows[].remaining` / `used`：OpenCode Go 窗口的百分比。
- `magpie.balances[]`：余额条目（如 Runtoken），`balance` 直接展示字符串。
- `usage_today.summary`：今日 4 项 KPI（Tokens、Calls、费用、缓存命中率）。
- `usage_today.top_models`：按费用降序，最多 3 条。
- `usage_today.hourly`：固定 24 条（`hour` 为 0–23），`segs` 依次为
  Top1 / Top2 / Top3 / other 的美元费用分段，用于堆叠柱状图。
- `reset_time` / `resets_at`：ISO 8601 UTC；`1970-01-01T00:00:00Z` 表示已满额/可立即使用。
- `demo`：可选；内置演示数据为 `true`。`cached`、`cache_age_sec`、
  `cooldown_active`、`data_source` 由服务端补齐或覆盖。

### 3. `demo`：内置演示模式

```bash
python3 server.py --demo
```

完全不执行本机 CLI，也不读取任何账号数据。示例数据包含：

- Gemini / Claude 的 Weekly + 5h 周期额度
- OpenCode Go 的 5h / 7d / Month 三个窗口
- Runtoken 余额
- 今日 Tokens / Calls / 费用 / 缓存命中 4-KPI
- Top 3 模型与 24 小时堆叠柱状图

## iPhone 4s「添加到主屏幕」全屏设置

1. 确保 iPhone 4s 与电脑连接同一个 Wi-Fi 局域网。
2. 在 iPhone 4s 的 Safari 中打开启动日志打印的 `http://192.168.x.x:18490/` 地址。
3. 把手机横过来使用 480×300 横屏桌搭界面。
4. 点击 Safari 底部工具栏的「分享」按钮，选择 **「添加到主屏幕」**。
5. 从主屏幕图标启动时，页面会通过 `apple-mobile-web-app-capable` 进入无地址栏
   全屏模式，状态栏为黑色。

如果第一次打开不是全屏，请删除主屏幕图标后重新添加；确认添加的是局域网 URL，
而不是 `file://` 或历史缓存页面。页面每 60 秒自动刷新一次，右上角/底部刷新键
可手动触发（带 15 秒强制刷新冷却）。

## 跨平台启动

### Windows（PowerShell）

```powershell
# 实时模式（自动探测 agy / magpie）
.\start_monitor.ps1

# 演示模式
.\start_monitor.ps1 -Demo

# 自定义 JSON 文件
.\start_monitor.ps1 -JsonFile .\quota.json

# 显式指定 CLI
.\start_monitor.ps1 -AgyBin "$env:LOCALAPPDATA\agy\bin\agy.exe" -MagpieBin "$env:LOCALAPPDATA\Programs\magpie\magpie.com"

# 停止
.\stop_monitor.ps1
```

`start_monitor.ps1` 会后台启动进程、写入 `server.pid`、轮询 `/health`，并打印
`Data mode`、`Local URL`、`LAN URL` 与防火墙提示。端口默认 `18490`，可用
`-Port` 覆盖。

### macOS / Linux

```bash
cd apps/quota-monitor
python3 server.py --demo
# 或实时模式
python3 server.py
# 或自定义 JSON
python3 server.py --json-file ~/quota.json
```

需要 Python 3.8+，不需要 `pip install`。局域网访问时，请确保系统防火墙允许
对应 TCP 端口（默认 `18490`）。

## HTTP 接口

| 路径 | 说明 |
| --- | --- |
| `/` | 三屏横滑仪表盘（纯 ES5） |
| `/api/quota` | 聚合后的 JSON；`?force=1` 可在实时模式下强制刷新（15 秒冷却） |
| `/health` | 健康状态、当前模式、演示回退原因、JSON 文件可用性 |
| `/icon.png` | 纯 Python 生成的 120×120 应用图标 |
| `/apple-touch-icon.png` | iOS 主屏幕图标别名 |

## 隐私与安全

- 实时模式只执行只读查询命令，不写入账号或额度数据。
- API 输出不包含 API Key、provider key ID、session ID、用户名或本地路径。
- `--json-file` 的内容由调用方负责脱敏；服务端只读取并转发面板所需字段。
- 面板没有登录鉴权，**只应在可信局域网内运行**，不要直接暴露到公网。
- `--demo` 模式不访问任何账号或本机 CLI，适合截图、演示和开源预览。

## 目录结构

```text
quota-monitor/
├── server.py           # 标准库后端：数据源、缓存、演示数据、图标
├── index.html          # 100% ES5 三屏横滑前端
├── start_monitor.ps1   # Windows 后台启动器
├── stop_monitor.ps1    # Windows 停止器
├── README.md
├── LICENSE             # MIT
└── .gitignore
```

## License

[MIT](LICENSE)
