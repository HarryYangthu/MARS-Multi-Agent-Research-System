# mars-app 开发约束

MARS 应用提供六页工作台、底部指令栏、项目设置、任务控制、交互图表与报告。研究和实验执行由 `../mars-core` 负责。

## 硬约束
1. 控制与状态经 `mars.api`，`server/mars_app/core.py` 是加载入口，当前检查 API_VERSION 8。详细视图只读 runs 产物，任务与研究的内部数据库由内核管理。新增接口在报告登记，由集成统一升版。
2. 只修改分配范围。研究约定存于项目 tasks/，任务存于 runs/jobs/，内核能力通过公开接口接入。
3. 缺内核、产物或命令失败时如实报错。测试允许明确的模型和协议替身，生产结果来自实际执行。
4. 算力操作经确认卡，研究约定经确认后启动。三种审批方式和运行中介入调用公开研究接口，所选候选由内核验证。
5. 内核产物字段只增不删，读取时对缺失字段容错，不因为新字段报错。
6. 服务端 server/mars_app 源码含子目录上限 6,500 行，前端 web/src 上限 11,000 行，按 wc -l 含空行和注释。优先删改旧实现，每个新机制有测试。
7. 保留可拖动宽度的三栏布局，中英文界面仅提供标签、状态、数值、操作和必要错误。模型与实验内容来自项目和产物。
8. 修改前端后最后重新构建 web/dist，构建清理旧 hash 产物。应用测试与前端构建串行执行。
9. 本阶段只修改工作区文件，提交由用户完成。报告、运行、缓存和临时产物保持忽略。

## 目录
- `server/mars_app/core.py`：加载 `mars.api`、版本检查
- `server/mars_app/artifacts.py`：读取并汇总运行产物、人工确认候选（纯函数）
- `server/mars_app/launcher.py`：校验并写出研究约定、经 `mars.api` 启动
- `server/mars_app/export/`：旧运行的 Word / PPT / Excel 导出，context.py 整理已有产物，文件写入应用 exports 目录。块报告通过 mars.api 导出
- `server/mars_app/models_config.py`：本机模型与 env_files 设置，Key 不出接口，体检经 mars.api.check_models，档案保存在本机
- `server/mars_app/verify.py` 与 hpo.py 通过公共 API 提交独立任务，兼容读取旧记录
- `server/mars_app/main.py`：FastAPI 路由、SSE 事件流、托管前端构建
- `web/`：Vite + React + TypeScript 前端
- `tests/`：单元测试

## 验证

`cd mars-app && ../.venv/bin/python -m pytest -q`。前端执行 npm ci、npm test 和 npm run build。
