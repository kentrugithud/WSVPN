import ssl

_ctx = None


def ssl_ctx():
    """SSL-контекст: корневые сертификаты certifi + системные (нужно для старых Windows 7/8.1)."""
    global _ctx
    if _ctx is None:
        try:
            import certifi
            _ctx = ssl.create_default_context(cafile=certifi.where())
            try:
                _ctx.load_default_certs()
            except Exception:
                pass
        except Exception:
            _ctx = ssl.create_default_context()
    return _ctx
