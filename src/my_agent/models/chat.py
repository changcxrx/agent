import os

from dotenv import load_dotenv
from langchain_openai import ChatOpenAI


def create_chat_model():
    load_dotenv()
    api_key = os.getenv("OPENAI_API_KEY", "")
    base_url = os.getenv("OPENAI_BASE_URL", "")
    model = os.getenv("OPENAI_MODEL", "")
    if not all((api_key, base_url, model)) or "your-" in api_key or "example.com" in base_url:
        raise ValueError("请先在 .env 中填写真实的 OPENAI_API_KEY、OPENAI_BASE_URL 和 OPENAI_MODEL。")
    return ChatOpenAI(model=model, api_key=api_key, base_url=base_url, temperature=0)
