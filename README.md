# 小莹选品工作台

面向东南亚 TikTok / 抖音选品的本地桌面工具：**榜单采集 → 商品库 → 利润测算**，内嵌 WebView2 浏览器完成登录与页面操作，数据全部存本机，不上传。

![界面预览](assets/界面预览.png)

## 功能

- **工作台**：KPI 只读本机商品库，取不到就如实留零，不编造数字。
- **半自动选品**：FastMoss / 郑和数据 / 飞瓜数据三个平台；按名次区间采集榜单与详情，可选空跑、总时长上限、详情等待、断点续采；登录态在内置浏览器保持。
- **商品库**：浏览本机已采集全量商品、筛选、查看主图、导出 CSV、以图搜款（1688）、删除 / 备份 / 恢复。
- **利润测算**：成本假设口径、汇率与平台费率联网刷新、估算净利率过滤。
- **内置浏览器**：`Ctrl+B` 打开，WebView2 内嵌，登录一次保持 Cookie 登录态。

## 安装与启动（Windows）

解压后双击 `启动.bat` 即可——包内自带便携版 Python（`py\`），无需另装 Python、不配环境变量。

命令行方式：

```bat
py\pythonw.exe run.py    :: 用自带 Python
python run.py            :: 用系统 Python（3.10+，先 pip install -r requirements.txt）
```

若 `py\` 目录被删，也可安装官方 Python 3.13（勾选 Add to PATH）后运行 `安装依赖.bat` 补齐依赖。

## 配置

`config.json`（与程序同目录，缺失字段按默认值补齐）：

- `endpoints`：模型端点与端口集中配置，换端口只改这一处。
- `profit`：成本率、平台佣金 / 支付 / 提现费率、汇率覆盖等利润口径。
- `selection`：空跑、总时长、详情等待、断点续采等采集开关。
- `browser`：自定义 UA、代理、账号隔离、指令超时。

字段示例见 `config.example.json`。

## 目录结构

```
小莹AI/
├─ run.py                 # 入口
├─ config.json            # 运行时配置（本机，不入库）
├─ requirements.txt       # 依赖清单
├─ 启动.bat / 安装依赖.bat / 启动.sh
├─ docs/
│  ├─ pages/              # 选品 / 商品库 / 利润 / 设置等前端页
│  ├─ js/  css/           # 前端脚本与样式
│  └─ data/               # 本地参考数据（税率等）
├─ runtime/               # 截图、导出、SQLite、日志（运行时生成）
├─ tests/                 # unittest 单测
└─ xiaoying/              # 后端 Python 包
```

## 测试与自检

```bat
:: 全量单测
py\python.exe -m unittest discover -s tests -t .

:: 离线自检（必备文件 / 配置 / 端点 / 磁盘 / 运行目录）
py\python.exe selfcheck_run.py --check
```

## 数据说明

商品库、观测历史、回填结果都写在本机 `runtime` 的 SQLite 与导出目录；Key / Token 按本机密钥库加密落盘，不随日志外发。
