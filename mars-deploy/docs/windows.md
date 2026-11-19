# Windows 适配与验证

离线包面向 Windows 10/11 x64、普通用户权限。安装器提供 Python、Node、Git、编码代理和依赖；工作台只监听本机。

## 启动与检查

解压匹配的依赖包、代码包后，在安装根目录运行：

```bat
install.cmd
mars-check.cmd
mars-app.cmd
```

在已配置目标模型、服务器和项目数据的机器上执行在线检查：

```bat
mars-check.cmd --live --remote --sources --evaluate
```

结果保存在 code\mars-deploy\local\checks。离线检查覆盖文件锁、路径、应用、沙箱和依赖；在线检查覆盖模型、编码代理、SSH 和评测。当前发布准备没有进行 Windows 实机验收。

## 平台限制

普通用户沙箱通过低完整性级别限制候选目录之外的写入，并通过完整性标签阻止读取指定凭据。目录与凭据标签会保留到会话结束之后。包装器不能强制限制网络为本机网关；接受该限制的目标机器在 local/mars.env 中设置：

```text
MARS_SANDBOX_WINDOWS_NETWORK=unrestricted
```

要求严格读取隔离的分析脚本在当前 Windows 包装器中被拒绝。需要系统网络隔离时采用经目标环境验证的系统沙箱；Linux 包装器使用 bubblewrap。

## 常见现象

| 现象 | 处理 |
| --- | --- |
| SSH 拒绝私钥权限 | 用目标账号核对密钥 ACL；检查报告会保留 OpenSSH 错误 |
| 找不到可改文件或固定版本文件 | 路径大小写与 Git 文件名保持一致 |
| 中文输出乱码 | 使用包内启动器，启动器设置 PYTHONUTF8=1 |
| 已有进程正在执行 | 确认任务状态后重试；Windows 文件锁为排他锁 |
| 本机路径可见，远端数据不可见 | 在执行环境中选同名服务器，数据集登记为“服务器”并填写绝对 POSIX 路径 |

长时任务使用后台 worker；系统睡眠会暂停计算，关闭网页不结束任务。
