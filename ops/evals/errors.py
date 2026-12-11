"""运行器自身抛出的可预期错误：CLI 统一映射为退出码 2（运行错误）。"""


class EvalError(Exception):
    """评测运行错误的基类。"""

    exit_code = 2


class DatasetError(EvalError):
    """评测集/评分 CSV 结构不合法。"""


class ConfigError(EvalError):
    """命令行或环境配置不合法。"""


class InputError(EvalError):
    """外部输入未通过安全载入层（schema / 大小 / 深度 / 重复键 / 危险键）。

    统一从这里抛出，CLI 映射为退出码 2；错误信息只带字段路径与规则名，
    不回显被拒绝的外部键名（避免把攻击者的键名写进日志与报告）。
    """


class ReportingError(EvalError):
    """报告写出失败。"""
