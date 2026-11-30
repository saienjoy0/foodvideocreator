"""Adjacent-frame repair using motion-aligned, independently clean pixels.

For large regions require agreement from two unoccluded temporal donors.
Do not hallucinate a replacement for an area never observed in the clip.
The independent semantic inspector remains mandatory after this repair.
"""
import numpy as np
import cv2

def mask_for(img,overlays,attempt=1):
    from .v11_frame_tools import box_pixels
    h,w=img.shape[:2]; mask=np.zeros((h,w),np.uint8)
    pad=min(18,2+2*attempt)
    for o in overlays:
        if o.get("kind") not in {"subtitle","logo","account_id","title","ui","safety"}:
            raise ValueError("UNKNOWN_OVERLAY_KIND")
        a,b,c,d=box_pixels(o["box"],w,h)
        mask[max(0,b-pad):min(h,d+pad),max(0,a-pad):min(w,c+pad)]=255
    return mask

def temporal_repair(img,overlays,neighbors,*,attempt=1):
    from .v11_frame_tools import inpaint_frame
    mask=mask_for(img,overlays,attempt); missing=mask>0
    area=float(missing.mean())
    if not area:return img.copy()
    if area>.40:raise RuntimeError("MASK_TOO_LARGE_FOR_SAFE_REPAIR")
    # Safety translation must remain exact; local renderer handles labels.
    if any(x["kind"]=="safety" for x in overlays):
        return inpaint_frame(img,overlays,attempt=attempt)
    if area<=.20 and attempt==1:
        return inpaint_frame(img,overlays,attempt=attempt)
    h,w=mask.shape
    yy,xx=np.mgrid[:h,:w].astype(np.float32)
    gray=cv2.cvtColor(img,cv2.COLOR_BGR2GRAY)
    ring=(cv2.dilate(mask,np.ones((15,15),np.uint8))>0)&~missing
    donors=[];valid=[]
    for other,other_overlays in neighbors:
        if other.shape!=img.shape:continue
        om=mask_for(other,other_overlays,attempt)
        og=cv2.cvtColor(other,cv2.COLOR_BGR2GRAY)
        # Inpaint only the grayscale registration inputs so logos do not dominate motion.
        g1=cv2.inpaint(gray,mask,5,cv2.INPAINT_TELEA)
        g2=cv2.inpaint(og,om,5,cv2.INPAINT_TELEA) if om.any() else og
        flow=cv2.calcOpticalFlowFarneback(g1,g2,None,.5,3,21,3,5,1.2,0)
        mx,my=xx+flow[:,:,0],yy+flow[:,:,1]
        warped=cv2.remap(other,mx,my,cv2.INTER_LINEAR,borderMode=cv2.BORDER_CONSTANT)
        omw=cv2.remap(cv2.dilate(om,np.ones((5,5),np.uint8)),mx,my,cv2.INTER_NEAREST,borderMode=cv2.BORDER_CONSTANT,borderValue=255)
        good=(omw==0)&(mx>=1)&(mx<w-2)&(my>=1)&(my<h-2)
        compare=ring&good
        if compare.sum()<max(20,ring.sum()*.5):continue
        diff=np.abs(warped.astype(np.float32)-img.astype(np.float32)).mean(axis=2)
        if np.median(diff[compare])>14 or np.quantile(diff[compare],.9)>40:continue
        donors.append(warped);valid.append(good)
    # Require matching pixels in two separate donors, not a single unverified warp.
    result=img.copy();remaining=missing.copy()
    for i,a in enumerate(donors):
        for j in range(i+1,len(donors)):
            b=donors[j]
            agree=np.max(np.abs(a.astype(np.int16)-b.astype(np.int16)),axis=2)<=18
            take=remaining&valid[i]&valid[j]&agree
            result[take]=((a[take].astype(np.uint16)+b[take].astype(np.uint16))//2).astype(np.uint8)
            remaining[take]=False
    if remaining.any():
        # Only small uncovered regions can use the local fallback. Large
        # unobserved regions are blocked rather than fabricated.
        if remaining.mean()>.04:
            if area<=.20:return inpaint_frame(img,overlays,attempt=attempt)
            raise RuntimeError("TEMPORAL_DONORS_INSUFFICIENT")
        result=cv2.inpaint(result,remaining.astype(np.uint8)*255,min(12,3+attempt),cv2.INPAINT_TELEA)
    result[~missing]=img[~missing]
    return result
