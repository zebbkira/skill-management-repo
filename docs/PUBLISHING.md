# 公共工具仓库与个人数据

此项目的公共版本仅包含程序代码、自动化测试、通用文档、配置模板及空数据目录。首次公开发布使用全新 Git 历史，不继承个人工作仓库的提交。

默认排除：

- `skills/` 下除 `.gitkeep` 外的所有内容。
- `registry/devices/` 下除 `.gitkeep` 外的所有设备报告。
- 本机 `config.yaml`、`.env*`（示例模板除外）。
- `.skillmgr/`、`.reasonix/`、`.zcode/`、`.worktrees/`、缓存与生成输出。

发布前可运行：

```bash
git ls-files skills registry/devices
# 只应显示两个 .gitkeep 文件
git check-ignore skills/example/SKILL.md registry/devices/example.yaml config.yaml .env
python -m pytest -q
```

`.gitignore` 不能撤回已经跟踪的文件，也不能阻止 `git add -f`。不要在公共工作副本中强制添加个人数据。多设备私人同步需要另一个指向自己私有 GitHub 仓库的工作副本，具体设置见 README。
