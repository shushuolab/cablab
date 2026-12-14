/**
 * 404 Not Found page.
 */

import { useNavigate } from "react-router-dom";

export default function NotFound() {
  const navigate = useNavigate();
  return (
    <div className="page not-found">
      <h1>404</h1>
      <p>页面不存在</p>
      <button onClick={() => navigate("/")}>返回首页</button>
    </div>
  );
}
