// On-device photo compression (~250-400 KB JPEG) for fast Store -> Home Server uploads.
// Leaves .HEIC files untouched as fallback if browser cannot decode HEIC natively.

export async function compressForUpload(file, maxSide = 1536, quality = 0.82) {
  const name = (file.name || "photo.jpg").toLowerCase();
  if (name.endsWith(".heic") || name.endsWith(".heif")) {
    return file; // Server uses pillow-heif to decode iPhone HEIC cleanly
  }
  return new Promise((resolve) => {
    const img = new Image();
    const url = URL.createObjectURL(file);
    img.onload = () => {
      let { width: w, height: h } = img;
      const longest = Math.max(w, h);
      if (longest > maxSide) {
        const scale = maxSide / longest;
        w = Math.round(w * scale);
        h = Math.round(h * scale);
      }
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      canvas.getContext("2d").drawImage(img, 0, 0, w, h);
      URL.revokeObjectURL(url);
      canvas.toBlob(
        (blob) => {
          if (!blob) return resolve(file);
          resolve(new File([blob], file.name.replace(/\.\w+$/, ".jpg"), { type: "image/jpeg" }));
        },
        "image/jpeg",
        quality
      );
    };
    img.onerror = () => {
      URL.revokeObjectURL(url);
      resolve(file);
    };
    img.src = url;
  });
}
