# 波陶牌记

《Warframe》波陶牌（Portau）的非官方桌面助手。把小窗置顶，手动记录双方出牌和补牌，随时查看比分、合法落点和走法建议。

程序在本机计算，运行时无需登录或联网。不读屏，不读取或控制游戏进程。

**[下载 Windows 11 x64 免安装版（GitHub Releases）](https://github.com/Byan-L/BoTaoPaiJi/releases/latest)**

选择文件名以 `Windows-x64.zip` 结尾的附件，按发布页说明校验。**完整解压**后双击 `波陶牌记.exe`，保留同目录的 `_internal` 文件夹。无需安装 Python。

## 记一局牌

1. **开局**　点「新局」，选先手，填开场牌和双方手牌。已经开打就选「中途接入」。
2. **看建议**　轮到我方时，看左下角的最终建议。默认深度计算最多 10 秒，关闭「深度」可切换到 2 秒快速计算。实际走法一致时，点「自动最优」或「采用建议」记录这一步。
3. **保存**　默认退出时不保存。按 `Ctrl+S` 另存，按 `Ctrl+O` 打开，或在「更多」开启自动保存。

补牌、纠错和回看的操作请见随包的 `使用说明.txt`。

偏好和自动存档位于 `%LOCALAPPDATA%\BoTaoPai`。更新前退出程序，备份手动存档，再将新版解压到新目录。

## 从源码运行

在 Windows x64 上使用 64 位 Python 3.12。在源码根目录打开 PowerShell，首次安装依赖需访问软件源。

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.txt
.\.venv\Scripts\python.exe -B -m botao_pai
```

## 许可

作者 Byan-L。自研程序和原创图标采用 [MIT 许可](LICENSE)。第三方组件许可见随包的 `许可声明.txt`。
