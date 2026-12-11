def retry_after_seconds(header: str) -> int | None:
    if header.isascii() and header.isdecimal() and len(header) < 16:
        return max(1, int(header))
    return None