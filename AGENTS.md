# 项目开发指引

## 项目目标

这是一个自学习开发的智能体项目。

## 开发环境

- 使用 Conda 环境 my_agent。
- 前端由 FastAPI 提供，端口为 6888。

## 开发约定

- 原始会话 JSONL 只追加，不因上下文压缩而删除或覆盖。
- 新功能应尽量与现有架构保持一致。
- 敏感配置放在 .env，不写入代码或文档。

## 验证

修改代码后，在 my_agent 环境运行：

```bash
PYTHONPATH=src python -m unittest discover -s tests
```
