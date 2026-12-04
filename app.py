import os
import re
import shutil
import subprocess
import tempfile
import uuid
import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

app = FastAPI()

class RenderRequest(BaseModel):
    image_urls: list[str]
    audio_url: str
    duration_per_image: float = 4.0
    crf: int = 26

def fix_gdrive_url(url: str, is_image: bool = True) -> str:
    match = re.search(r'(?:/d/|id=)([a-zA-Z0-9_-]{25,})', url)
    if "drive.google.com" in url and match:
        file_id = match.group(1)
        if is_image:
            # ఇమేజెస్ కోసం డైరెక్ట్ Google CDN లింక్ (ఎప్పుడూ HTML ఇవ్వదు)
            return f"https://lh3.googleusercontent.com/d/{file_id}"
        else:
            # ఆడియో కోసం డైరెక్ట్ డౌన్‌లోడ్ లింక్
            return f"https://drive.google.com/uc?export=download&confirm=t&id={file_id}"
    return url

@app.get("/health")
def health():
    return {"status": "ok"}

@app.post("/render")
def render_reel(req: RenderRequest):
    if not req.image_urls or not req.audio_url:
        raise HTTPException(status_code=400, detail="image_urls and audio_url are required")

    job_id = str(uuid.uuid4())
    work_dir = tempfile.mkdtemp(prefix=f"reel_{job_id}_")
    input_txt = os.path.join(work_dir, "images.txt")
    audio_path = os.path.join(work_dir, "audio.mp3")
    output_mp4 = os.path.join(work_dir, "output_720p.mp4")

    try:
        # 1. ఆడియో డౌన్‌లోడ్
        clean_audio_url = fix_gdrive_url(req.audio_url, is_image=False)
        a_resp = requests.get(clean_audio_url, timeout=60)
        a_resp.raise_for_status()
        if len(a_resp.content) < 1000:
            raise HTTPException(status_code=400, detail="Downloaded audio file is empty or invalid")
        with open(audio_path, "wb") as f:
            f.write(a_resp.content)

        # 2. ఇమేజెస్ డౌన్‌లోడ్
        lines = []
        for idx, url in enumerate(req.image_urls):
            clean_img_url = fix_gdrive_url(url, is_image=True)
            img_resp = requests.get(clean_img_url, timeout=60)
            img_resp.raise_for_status()
            
            content_type = img_resp.headers.get("Content-Type", "")
            if "text/html" in content_type or len(img_resp.content) < 1000:
                raise HTTPException(status_code=400, detail=f"Image {idx} URL ({url}) did not return a valid image (got {content_type})")

            img_path = os.path.join(work_dir, f"img_{idx}.jpg")
            with open(img_path, "wb") as f:
                f.write(img_resp.content)
            
            lines.append(f"file '{img_path}'")
            lines.append(f"duration {req.duration_per_image}")

        last_img = os.path.join(work_dir, f"img_{len(req.image_urls)-1}.jpg")
        lines.append(f"file '{last_img}'")

        with open(input_txt, "w", encoding="utf-8") as f:
            f.write("\n".join(lines))

        crf_val = max(23, min(28, req.crf))
        vf_filter = (
            "scale=720:1280:force_original_aspect_ratio=decrease,"
            "pad=720:1280:(ow-iw)/2:(oh-ih)/2:black,"
            "setsar=1,fps=24,format=yuv420p"
        )

        cmd = [
            "ffmpeg", "-y",
            "-f", "concat", "-safe", "0", "-i", input_txt,
            "-i", audio_path,
            "-vf", vf_filter,
            "-c:v", "libx264", "-preset", "veryfast", "-crf", str(crf_val),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "96k",
            "-movflags", "+faststart",
            "-shortest",
            output_mp4
        ]

        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0 or not os.path.exists(output_mp4):
            raise HTTPException(status_code=500, detail=f"FFmpeg error: {proc.stderr[-500:]}")

        return FileResponse(
            path=output_mp4,
            media_type="video/mp4",
            filename="reel_720p.mp4"
        )

    except HTTPException:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise
    except Exception as e:
        shutil.rmtree(work_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=str(e))
