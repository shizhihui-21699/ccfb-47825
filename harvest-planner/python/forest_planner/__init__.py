"""forest_planner —— 林场采伐作业设计 Python 优化模块。

被 C# HarvestPlanService 通过子进程调用：
    python -m forest_planner.cli solve --input request.json --output result.json \
        [--mode balanced|profit|stable] [--epsilon 1234] [--single]
    python -m forest_planner.cli health
    python -m forest_planner.synthetic_data --out data/forest_farm.json
"""
__version__ = "1.0.0"
