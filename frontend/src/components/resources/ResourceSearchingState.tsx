import MascotArt from "@/components/home/MascotArt";
import { useMascotStore } from "@/stores/mascot";

export default function ResourceSearchingState() {
  const mascot = useMascotStore((state) => state.selected);

  return (
    <div className="resource-search-state" role="status">
      <div className="resource-search-scene" key={mascot} data-mascot={mascot} aria-hidden="true">
        <div className="resource-search-mascot">
          <MascotArt variant={mascot} />
        </div>
        <div className="resource-search-paper resource-search-paper--back" />
        <div className="resource-search-paper resource-search-paper--front">
          <div className="resource-search-paper-title" />
          <div className="resource-search-paper-lines" />
        </div>
        <div className="resource-search-lens">
          <div className="resource-search-lens-glint" />
        </div>
        <div className="resource-search-marks" />
      </div>
      <h2>AI 正在为你查找资料</h2>
      <p>
        <span>这可能需要一点时间。</span>
        <span>你可以先去学习，稍后回来看看。</span>
      </p>
    </div>
  );
}
