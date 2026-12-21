import httpx

from config import DEEPGRAM_API_KEY

_DEEPGRAM_URL = "https://api.deepgram.com/v1/listen"
_PARAMS = {
    "model": "nova-3",
    "language": "ru",
    "punctuate": "true",
    "smart_format": "true",
}


async def transcribe_audio(file_path: str) -> str:
    """Send an audio file to Deepgram (nova-3) and return the transcribed Russian text."""
    if not DEEPGRAM_API_KEY:
        raise RuntimeError("голосовые не подключены: нет DEEPGRAM_API_KEY в .env")
    with open(file_path, "rb") as f:
        audio = f.read()

    headers = {
        "Authorization": f"Token {DEEPGRAM_API_KEY}",
        "Content-Type": "audio/ogg",
    }

    async with httpx.AsyncClient(timeout=120.0) as client:
        response = await client.post(
            _DEEPGRAM_URL, headers=headers, params=_PARAMS, content=audio
        )
        response.raise_for_status()
        data = response.json()

    return data["results"]["channels"][0]["alternatives"][0]["transcript"]
