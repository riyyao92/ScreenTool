# ScreenTool 屏幕录制工具
<img width="855" height="758" alt="image" src="https://github.com/user-attachments/assets/e872c6ff-6e19-480f-9cf6-c0cd48b7cdee" />


一款基于 Python 开发的轻量级桌面屏幕录制软件，支持一键打包为独立 `.exe` 程序运行。

## ✨ 核心功能
- 支持桌面屏幕区域/全屏录制
- 界面简洁，开箱即用
- 支持通过 PyInstaller 一键编译为 Windows 可执行文件

## 🚀 快速使用

### 方式一：直接运行成品（推荐普通用户）
前往本仓库右侧的 **[Releases](https://github.com)** 页面，下载最新的 `.exe` 安装包，双击即可运行，无需配置任何环境。

### 方式二：从源码运行与打包（适合开发者）
1. 克隆或下载本项目源码：
   ```bash
   git clone https://github.com/riyyao92/ScreenTool
   cd ScreenTool
   ```
2. 安装依赖库：
   ```bash
   pip install -r requirements.txt
   ```
3. 运行主程序或执行一键打包脚本：
   ```bash
   python screen_tool_v2.py
   # 或双击运行 build.bat 生成 exe 文件
   ```
