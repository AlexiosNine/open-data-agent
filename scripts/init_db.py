#!/usr/bin/env python3
"""
数据库初始化脚本
创建所需的表结构和初始数据
"""
import asyncio
import sys
from pathlib import Path

# 添加项目根目录到路径
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.open_data_agent.core.config import get_settings


async def init_database() -> None:
    """初始化数据库"""
    settings = get_settings()

    print("正在初始化数据库...")

    # TODO: 实现数据库表创建逻辑
    # 1. 创建 agents 表
    # 2. 创建 datasources 表
    # 3. 创建 semantic_models 表
    # 4. 创建 business_knowledge 表
    # 5. 创建 conversations 表
    # 6. 创建 api_keys 表

    print("数据库初始化完成!")


if __name__ == "__main__":
    asyncio.run(init_database())
