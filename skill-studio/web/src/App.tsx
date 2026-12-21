import { Link, Route, Routes } from "react-router-dom";
import Layout from "./components/Layout";
import WorkbenchPage from "./pages/WorkbenchPage";
import BenchmarkMatrixPage from "./pages/BenchmarkMatrixPage";
import SkillEditorPage from "./pages/SkillEditorPage";

function NotFoundPage() {
  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 16 }}>
      <div className="hero">
        <div>
          <h1>页面不存在</h1>
          <p>该地址没有对应的页面，请回到工作台继续操作。</p>
        </div>
      </div>
      <div className="card">
        <Link className="btn btn-primary" to="/">
          返回工作台
        </Link>
      </div>
    </div>
  );
}

export default function App() {
  return (
    <Layout>
      <Routes>
        <Route path="/" element={<WorkbenchPage />} />
        <Route path="/benchmarks/:id" element={<BenchmarkMatrixPage />} />
        <Route path="/assets/:id/edit" element={<SkillEditorPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Routes>
    </Layout>
  );
}