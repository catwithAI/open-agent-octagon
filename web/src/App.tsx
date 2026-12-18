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
      title="Page not found"
      detail="The requested console route does not exist."
      action={
        <Link to="/" className="btn btn-primary">
          Back to Runs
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