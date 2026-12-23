import os
from functools import lru_cache

import tiktoken


@lru_cache
def tokenizer():
    try:
        return tiktoken.get_encoding(os.getenv("TOKEN_ENCODING", "cl100k_base"))
    except Exception:
        return None


def count(text):
    enc = tokenizer()
    return len(enc.encode_ordinary(text)) if enc else len(text.encode())
