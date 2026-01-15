.PHONY: help install dev test lint format clean run

help:
	@echo "Open Data Agent - 开发命令"
	@echo ""
	@echo "安装命令:"
	@echo "  install       - 安装依赖"
	@echo ""
	@echo "开发命令:"
	@echo "  dev           - 启动开发服务器"
	@echo "  lint          - 代码检查"
	@echo "  format        - 代码格式化"
	@echo "  typecheck     - 类型检查"
	@echo ""
	@echo "测试命令:"
	@echo "  test          - 运行测试"
	@echo "  test-cov      - 运行测试并生成覆盖率"
	@echo ""
	@echo "工具命令:"
	@echo "  clean         - 清理缓存文件"
	@echo "  init-db       - 初始化数据库"
	@echo ""

install:
	poetry install

dev:
	poetry run uvicorn src.open_data_agent.api.main:app --reload --host 0.0.0.0 --port 8000

lint:
	poetry run ruff check src/ tests/

format:
	poetry run ruff format src/ tests/

typecheck:
	poetry run mypy src/

test:
	poetry run pytest tests/ -v

test-cov:
	poetry run pytest tests/ --cov=src --cov-report=html

clean:
	find . -type d -name __pycache__ -exec rm -rf {} +
	find . -type f -name "*.pyc" -delete
	rm -rf .pytest_cache .coverage htmlcov/
	rm -rf .mypy_cache

run:
	poetry run uvicorn src.open_data_agent.api.main:app --host 0.0.0.0 --port 8000

init-db:
	poetry run python scripts/init_db.py
