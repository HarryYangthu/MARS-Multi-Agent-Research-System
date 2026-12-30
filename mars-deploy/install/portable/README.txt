MARS 离线安装与启动

适用 Windows 10/11 x64。使用普通用户账户，选择可写的本机短路径。需要系统自带的 tar.exe、Windows PowerShell 和允许运行的命令文件。无须预装 Python 或 Node。

1. 将已构建前端的 Git 仓克隆到 MARS-Code，或解压源码并将仓库根目录命名为 MARS-Code。
2. 把 bundle 文件夹放在 MARS-Code 同一级。保留当前目录内的所有文件。
3. 双击 INSTALL.cmd 安装。安装过程只读取本地依赖，首次运行会校验文件。每台电脑、每个用户单独安装。
4. 双击 START.cmd 启动工作台，浏览器默认打开 http://127.0.0.1:8020/ 。首次启动会建立同级的 MARS-Research 工作区。
5. 可选。将历史包 runs 放到同一级，在工作台中接入。也可稍后导入 Context 包。历史结果供查阅，不会启动旧任务。
6. STOP.cmd 关闭工作台。CHECK.cmd 执行本地检查。关闭页面不会主动终止后台研究。

每台机器的环境和设置保存在 %LOCALAPPDATA%\MARS 下。不要把用户设置、凭据、项目源码或数据放进 bundle。更新代码后如果提示依赖不匹配，请使用匹配的 bundle 重新安装。
开展真实研究需要另配模型服务、研究项目及相应的计算环境。Windows 的沙箱能力和使用条件见 MARS-Code\mars-deploy\docs\windows.md。
仅在有权分发的范围内传递第三方依赖、历史数据和知识材料。
