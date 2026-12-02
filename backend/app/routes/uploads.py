import re
import uuid
import base64
import io
from pathlib import Path
from typing import Optional
from fastapi import APIRouter, HTTPException, UploadFile, File, Request
from pydantic import BaseModel
from PIL import Image

from ..config import UPLOADS_DIR

router = APIRouter(prefix="/api/upload", tags=["upload"])

ALLOWED_MIME_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}

MAX_FILE_SIZE_BYTES = 15 * 1024 * 1024  # 15 MB
MAX_IMAGE_DIMENSION = 2048  # Scale down if larger for fast upstream processing

class Base64UploadRequest(BaseModel):
    image: str
    filename: Optional[str] = "uploaded_image.jpg"

def optimize_and_save_image(image_bytes: bytes, original_ext: str, original_filename: str) -> tuple[str, int, int]:
    try:
        img = Image.open(io.BytesIO(image_bytes))
        img.verify()
        # Re-open after verify
        img = Image.open(io.BytesIO(image_bytes))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid image file: {str(e)}")

    orig_w, orig_h = img.size
    width, height = orig_w, orig_h

    # Resize if exceedingly large
    if max(orig_w, orig_h) > MAX_IMAGE_DIMENSION:
        if orig_w > orig_h:
            width = MAX_IMAGE_DIMENSION
            height = int(orig_h * (MAX_IMAGE_DIMENSION / orig_w))
        else:
            height = MAX_IMAGE_DIMENSION
            width = int(orig_w * (MAX_IMAGE_DIMENSION / orig_h))
        img = img.resize((width, height), Image.Resampling.LANCZOS)

    clean_name = re.sub(r"[^a-zA-Z0-9_.-]", "_", original_filename)
    if not clean_name.lower().endswith(original_ext.lower()):
        clean_name += original_ext

    saved_filename = f"{uuid.uuid4().hex}_{clean_name}"
    save_path = UPLOADS_DIR / saved_filename

    # Save format
    format_name = img.format or ("JPEG" if original_ext in [".jpg", ".jpeg"] else "PNG")
    if format_name.upper() == "JPEG" and img.mode in ("RGBA", "P"):
        img = img.convert("RGB")

    img.save(save_path, format=format_name, quality=92 if format_name.upper() in ("JPEG", "WEBP") else None)
    return saved_filename, width, height

@router.post("")
@router.post("/")
async def upload_image(request: Request, file: Optional[UploadFile] = File(None)):
    """
    Accepts an uploaded image file via multipart/form-data or JSON base64.
    Saves image into backend uploads directory and returns its relative serving URL.
    """
    # Check if request is JSON base64
    content_type = request.headers.get("content-type", "")
    if "application/json" in content_type:
        try:
            body = await request.json()
            payload = Base64UploadRequest(**body)
            raw_data = payload.image
            if "," in raw_data:
                header, encoded = raw_data.split(",", 1)
                mime = "image/jpeg"
                m = re.search(r"data:([^;]+);", header)
                if m:
                    mime = m.group(1).lower()
            else:
                encoded = raw_data
                mime = "image/jpeg"

            ext = ALLOWED_MIME_TYPES.get(mime, ".jpg")
            img_bytes = base64.b64decode(encoded)
            filename = payload.filename or f"image{ext}"
            saved_name, w, h = optimize_and_save_image(img_bytes, ext, filename)
            prefix = request.headers.get("x-forwarded-prefix", "").rstrip("/")
            serving_url = f"{prefix}/api/uploads/{saved_name}" if prefix else f"/api/uploads/{saved_name}"
            return {
                "url": serving_url,
                "relative_url": f"/api/uploads/{saved_name}",
                "filename": saved_name,
                "width": w,
                "height": h
            }
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Failed to process base64 image: {str(e)}")

    # Multipart file upload
    if file is None:
        raise HTTPException(status_code=400, detail="No file provided")

    mime = (file.content_type or "").lower()
    if mime not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported image type: {mime}. Allowed: JPEG, PNG, WEBP, GIF."
        )

    ext = ALLOWED_MIME_TYPES[mime]
    content = await file.read()
    if len(content) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds maximum allowed size of {MAX_FILE_SIZE_BYTES // (1024*1024)}MB"
        )

    original_name = file.filename or f"upload{ext}"
    saved_name, w, h = optimize_and_save_image(content, ext, original_name)
    prefix = request.headers.get("x-forwarded-prefix", "").rstrip("/")
    serving_url = f"{prefix}/api/uploads/{saved_name}" if prefix else f"/api/uploads/{saved_name}"

    return {
        "url": serving_url,
        "relative_url": f"/api/uploads/{saved_name}",
        "filename": saved_name,
        "width": w,
        "height": h
    }
