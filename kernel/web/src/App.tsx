import { Link, Route, Routes } from 'react-router-dom';
import { Layout } from './components/Layout';
import { RunsPage } from './pages/RunsPage';
import { NewRunPage } from './pages/NewRunPage';
import { RunDetailPage } from './pages/RunDetailPage';
import { EnvsPage } from './pages/EnvsPage';
import { EmptyState } from './components/StateMessage';

function NotFoundPage() {
  return (
    <EmptyState
      title="页面不存在"
      detail="请求的控制台路由不存在。"
      action={
        <Link to="/" className="btn btn-primary">
          返回执行记录
        </Link>
      }
    />
  );
}

export default function App() {
  return (
    <Routes>
      <Route element={<Layout />}>
        <Route index element={<RunsPage />} />
        <Route path="new" element={<NewRunPage />} />
        <Route path="runs/:runId" element={<RunDetailPage />} />
        <Route path="runs/:runId/attempts/:attemptId" element={<RunDetailPage />} />
        <Route path="envs" element={<EnvsPage />} />
        <Route path="*" element={<NotFoundPage />} />
      </Route>
    </Routes>
  );
}