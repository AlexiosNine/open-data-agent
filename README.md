# Open Data Agent - 基于 LangGraph + LangChain 的开源数据分析智能体

## 安装

```bash
# 使用 Poetry
poetry install

# 使用 pip
pip install -r requirements.txt
```

## 配置

```bash
# 复制配置模板
cp config.yaml.example config.yaml

# 编辑配置
vim config.yaml
```

## 运行

```bash
# 开发模式
poetry run uvicorn app.api.main:app --reload --host 0.0.0.0 --port 8000

# 生产模式
poetry run uvicorn app.api.main:app --host 0.0.0.0 --port 8000
```

## 开发

```bash
# 代码检查
make lint
make format

# 运行测试
make test
make test-cov
```

## 文档

- [架构设计](docs/ARCHITECTURE.md)
- [API 文档](docs/API.md)
- [开发指南](docs/DEVELOPMENT.md)
