/**
 * About page: app identity and legal information.
 */

import { useRef, type FC } from "react";
import { useNavigate } from "react-router-dom";
import { APP_VERSION } from "@/constants/appVersion";
import { OPEN_SOURCE } from "@/constants/openSource";
import PageHeader from "@/components/PageHeader";
import PressButton from "@/components/ui/PressButton";

const About: FC = () => {
  const navigate = useNavigate();
  const openingLicense = useRef(false);
  return (
    <div className="page about">
      <PageHeader title="关于" />
      <div className="about-hero">
        <img className="about-logo" src="/logo.png" alt="" />
        <h2 className="about-name">CabLab 社区版</h2>
        <span className="about-version">v{APP_VERSION}</span>
      </div>

      <section className="settings-section">
        <PressButton
          className="settings-row"
          onClick={() => {
            if (openingLicense.current) return;
            openingLicense.current = true;
            navigate("/open-source");
          }}
        >
          <span className="settings-row-title">开源许可证</span>
          <span className="settings-row-arrow" aria-hidden="true">
            &rsaquo;
          </span>
        </PressButton>
        <a
          className="settings-row"
          href={OPEN_SOURCE.sourceUrl}
          target="_blank"
          rel="noopener noreferrer"
        >
          <span className="settings-row-title">获取源码</span>
          <span className="settings-row-arrow" aria-hidden="true">
            &rsaquo;
          </span>
        </a>
      </section>

      <section className="settings-section">
        <h3>数据与服务</h3>
        <p>
          学习记录和上传资料由当前实例保存。生成内容时，所需资料会发送给实例配置的模型或语音服务。
        </p>
      </section>
    </div>
  );
};

export default About;
