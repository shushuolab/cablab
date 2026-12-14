import { useNavigate } from "react-router-dom";
import PageHeader from "@/components/PageHeader";
import { OPEN_SOURCE } from "@/constants/openSource";

export default function OpenSource() {
  const navigate = useNavigate();

  return (
    <div className="page open-source">
      <PageHeader
        title="开源许可证"
        onBack={() => {
          if ((window.history.state?.idx ?? 0) > 0) navigate(-1);
          else navigate("/about", { replace: true });
        }}
      />
      <section className="settings-section open-source-intro">
        <h2>CabLab 社区版</h2>
        <p>Copyright © 2026 CabLab contributors</p>
        <p>
          本项目原创代码采用 AGPL-3.0-only。你可以依照协议使用、修改和分发本项目。
          本软件按现状提供，不提供任何担保。完整条款以以下英文原文为准。
        </p>
        <a href={OPEN_SOURCE.sourceUrl} target="_blank" rel="noopener noreferrer">
          获取源码
        </a>
      </section>
      <details className="settings-section open-source-document">
        <summary>AGPL-3.0 完整原文</summary>
        <pre>{OPEN_SOURCE.license}</pre>
      </details>
      <details className="settings-section open-source-document">
        <summary>第三方软件与字体声明</summary>
        <pre>{OPEN_SOURCE.notices}</pre>
      </details>
    </div>
  );
}
