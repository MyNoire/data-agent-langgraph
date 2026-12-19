"""模型服务异常的重试判断。"""

from openai import BadRequestError, APIConnectionError, RateLimitError, InternalServerError


def is_retryable_model_error(exc: Exception) -> bool:
    """判断模型调用失败后是否值得用相同的输入重试。"""
    if isinstance(exc, BadRequestError) and exc.code == "bad_response_status_code":
        return True
    if isinstance(exc, APIConnectionError):
        return True
    if isinstance(exc, RateLimitError):
        return exc.code == "rate_limit_exceeded"
    if isinstance(exc, InternalServerError):
        return True
    return False