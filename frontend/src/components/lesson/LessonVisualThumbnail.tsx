import { useEffect, useRef, useState } from "react";
import { getLessonVisual, getVisualAsset } from "@/services/lessonVisual";
import UIIcon from "@/components/ui/UIIcon";

/** Load a private lesson image only when its card is near the viewport. */
export default function LessonVisualThumbnail({ lessonId }: { lessonId: string }) {
  const root = useRef<HTMLSpanElement>(null);
  const [url, setUrl] = useState("");
  useEffect(() => {
    const abort = new AbortController();
    let objectUrl = "";
    const load = async () => {
      try {
        const data = await getLessonVisual(lessonId, abort.signal);
        const image = data.manifest?.scenes[0]?.image_url;
        if (!image || abort.signal.aborted) return;
        const blob = await getVisualAsset(image, abort.signal);
        if (abort.signal.aborted) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      } catch {
        // The drawing icon remains available while visuals are unavailable.
      }
    };
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting)) {
          observer.disconnect();
          void load();
        }
      },
      { rootMargin: "160px" },
    );
    if (root.current) observer.observe(root.current);
    return () => {
      observer.disconnect();
      abort.abort();
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [lessonId]);
  return (
    <span ref={root} className="lesson-visual-thumbnail" aria-hidden="true">
      {url ? <img src={url} alt="" /> : <UIIcon name="pen" width="28" height="28" />}
    </span>
  );
}
