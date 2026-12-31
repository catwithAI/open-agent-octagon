import { Link, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import AuditDetailPage from "./pages/AuditDetailPage";
import DashboardPage from "./pages/DashboardPage";
import NewAuditPage from "./pages/NewAuditPage";
import RunnersPage from "./pages/RunnersPage";

function NotFoundPage() {
  return (
    <div className="view-enter">
      <div className="section-head">
        <div>
          <h1>页面不存在</h1>
          <p>该地址没有对应的页面，请回到总览看板继续查看体检记录。</p>
        </div>
      </div>
      <div className="card">
        <Link className="btn btn-primary" to="/">
          返回总览看板
        </Link>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/audits/:auditId" element={<AuditDetailPage />} />
        <Route path="/new" element={<NewAuditPage />} />
        <Route path="/runners" element={<RunnersPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </Layout>
  );
}
