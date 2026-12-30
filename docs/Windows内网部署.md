# Windows 内网部署

面向 Windows 10/11 x64 普通用户。选择有写入权限的本地短路径，例如 `D:\MARS`。电脑需要允许执行批处理、Windows PowerShell、系统 `tar.exe` 和随包提供的程序。首次部署可断网完成，无需预装 Python、Node 或编译前端。

## 目录与分发

```text
D:\MARS\
├─ MARS-Code\                       Git 仓库
│  ├─ mars-core\
│  ├─ mars-app\web\dist\            已构建的网页
│  └─ mars-deploy\                   安装实现与打包工具
├─ bundle\                          平台离线依赖与双击入口
│  ├─ INSTALL.cmd
│  ├─ START.cmd
│  ├─ STOP.cmd
│  ├─ CHECK.cmd
│  └─ MANIFEST.json
├─ runs\                            可选的历史快照
│  └─ <项目>\<研究编号>.mars-history.json
└─ MARS-Research\                   首次启动创建，已有内容保留
   └─ <课题>\
      ├─ context\
      │  ├─ Common\
      │  └─ <专题>\
      ├─ simulation\                可选，课题共用的仿真仓与数据
      └─ projects\<项目>\
         ├─ .mars\project.yaml
         ├─ tasks\                  研究约定
         ├─ workspace\              按需建立的执行副本
         └─ runs\                   执行记录、日志、检查点与产物
```

只发布 `MARS-Code` 仓的可公开内容。每个分发 ZIP 都解压到同一个父目录，确认没有多余的 `bundle\bundle` 或 `runs\runs`。不要把整套工作区、模型连接、令牌或私有研究资料提交到 Git。限定在有权使用和分发的范围内传递第三方依赖与研究材料。

## 一键安装与启动

1. 在父目录运行 `git clone <仓库地址> MARS-Code`。内网无法访问 Git 时，解压对应版本的源码包，确认有 `MARS-Code\mars-app\web\dist\index.html`。
2. 把完整的 `bundle` 放在代码仓旁。核对来源与单独提供的 SHA-256。双击 `bundle\INSTALL.cmd`，看到“安装检查通过”后关闭安装窗口。此时无需提供研究资料。
3. 双击 `bundle\START.cmd`，浏览器打开 [本机工作台](http://127.0.0.1:8020/)。首次直接运行 START 也会先安装。首次启动时自动创建同级 `MARS-Research`，如果目录已存在则登记可识别的项目。目录不可写时会提示选择其他位置。
4. 保持工作台窗口运行。关闭浏览器标签页不会关闭服务。确认任务状态后双击 `bundle\STOP.cmd`，可以关闭本套工作台。需要自检时双击 `bundle\CHECK.cmd`，等待各项检查结束，窗口会输出报告路径。自检包含本机回归测试，不需要连接真实模型。

同一台电脑的不同 Windows 账户各运行一次安装。程序在 `%LOCALAPPDATA%\MARS` 中按代码仓路径隔离虚拟环境、运行工具和 `local` 配置，安装时打印实际位置。已有配置会保留。工作台登记和已接入历史保存在 `local\app-data`，自检报告在 `local\checks`。转发时只需拷贝原始 `bundle`，请勿复制用户环境。

## 接入历史研究

把 `runs` 放在代码仓旁，打开或刷新[项目管理](http://127.0.0.1:8020/#/projects)，在“历史研究”点“一键接入历史研究”。页面显示新增、重复、冲突和无效数量。点一条研究可查看结果摘要、事件和已有的实验读数。移走原包后，已接入的快照仍可查看。

根目录的 `runs` 是可携带的只读快照集合。每份快照有内容校验值。相同记录会跳过，内容冲突不覆盖已有数据。接入不创建执行项目，也不会自动恢复未结题任务。续跑需保留原项目、执行目录、代码版本、数据与计算环境。

生成新的分享包时，在已安装平台依赖的环境中执行以下命令。导出目录应位于项目之外，分享前核对标题、研究编号与读数。

```powershell
python mars-deploy/build/export_history.py --output "D:\share\runs" "D:\MARS\MARS-Research\课题\projects\项目"
```

## 稍后导入 Context

进入“项目管理 → 研究目录 → 导入 Context”，选择本机文件夹或 ZIP，点击“检查并预览”，核对课题、专题和文件数，再点“确认导入”。导入后会显示各组 `Common + 专题`。新建项目时选择课题与共享知识专题，多个项目可共用同一份资料。

- 推荐 ZIP 内保留 `<课题>/context/Common/` 和 `<课题>/context/<专题>/`。每层都要有 UTF-8 的 `Rules.md` 与 `Background.md`，规则正文不能为空。只打包 `Common` 和专题时，可在预览前填写课题名。
- 支持单包多课题。每包最多 20,000 个条目，解压总量上限 512 MiB，单文件上限 256 MiB。导入不执行包内脚本，遇到路径冲突、链接、敏感配置等会拒绝。
- 已有同名知识不会被覆盖。若已在别处整理好内容，可手工放入 `MARS-Research\<课题>\context\`，刷新页面或重新扫描项目。核对专题后再创建或关联项目。
- 共享资料默认只读。项目自己的附件、任务、工作副本和运行日志均留在项目内。开展真实研究前须在本机配置模型服务、代码仓、数据、评测命令及所需的本地或远程算力。CPU 依赖不能替代远程训练配置。

## 更新与排查

先确认没有活动任务，停止工作台后再更新代码。依赖声明未变时可复用现有包。若提示依赖不匹配，获取对应版本的新包，完整替换旧 `bundle`，重新运行安装。不要混放两个版本。若提示端口被占用，在安装时打印的 `local\mars.env` 中设置 `MARS_APP_PORT=8021` 等空闲端口。仅在本机访问工作台。

若系统阻止运行，请由内网管理员核对文件来源、执行策略与权限。安装使用本地 wheel 和哈希清单，损坏或缺失时应重新复制完整包。自动校验可发现意外改动，发布者身份仍需通过可信渠道确认。Windows 沙箱可用范围见[平台限制](../mars-deploy/docs/windows.md#平台限制)。

## 维护者复现

在代码仓根目录使用 Python 3.11 或更高版本。来源为带 `MANIFEST.json` 的可信 Windows x64 构建包。可选 `--training` 补齐兼容的 CPU 科学计算依赖。构建器按文件清单提取依赖、校验哈希、重建相对路径锁并生成双击入口，排除来源包中的模型配置、旧代码与研究资料。输出目录必须尚未存在。

```powershell
python mars-deploy/build/portable_bundle.py <依赖来源ZIP> --training <训练依赖来源ZIP> --out ..\bundle
```

运行入口由 `mars-deploy/install/portable` 的模板生成。安装过程按平台和依赖声明匹配源码，使用 `--no-index --require-hashes` 安装，检查 Python 导入、Git 和 Node。发布前在目标 Windows 策略下分别验证普通账户首次安装、断网启动、重启、仅接入历史、后补知识与多账户隔离。
