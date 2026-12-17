from fastapi import APIRouter, HTTPException

router = APIRouter(prefix="/virtual-tryon", tags=["virtual-tryon"])

@router.get("/providers")
def provider_status():
    # Provider credentials and capability checks will be implemented server-side.
    return {"configured": False, "message": "Virtual Try-On provider integration is not configured yet."}

@router.post("/jobs", status_code=501)
def create_tryon_job():
    raise HTTPException(
        status_code=501,
        detail="Try-On processing will be enabled after provider selection, secure upload handling, consent capture and queue integration are completed."
    )
