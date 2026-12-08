import './styles/styles.css'
import { lazy, StrictMode, Suspense } from 'react'
import { createRoot } from 'react-dom/client'
import { BrowserRouter, Navigate, Route, Routes } from 'react-router'
import { AppLayout } from './components/layout'
import { ActionLink, EmptyState, PageHeader } from './components/ui'
import { Audit } from './pages/Audit'
import { DataExplorer } from './pages/DataExplorer'
import { Methodology } from './pages/Methodology'
import { Overview } from './pages/Overview'

const ExperimentLab = lazy(() => import('./pages/ExperimentLab').then(module => ({ default: module.ExperimentLab })))

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <BrowserRouter>
      <Routes>
        <Route element={<AppLayout />}>
          <Route index element={<Overview />} />
          <Route path="audit" element={<Audit />} />
          <Route path="data" element={<DataExplorer />} />
          <Route path="models" element={<Navigate to="/audit?mode=evaluation" replace />} />
          <Route path="experiments" element={<Suspense fallback={<EmptyState title="Loading Experiment Lab" state="loading">Reading the saved experiment workspace.</EmptyState>}><ExperimentLab /></Suspense>} />
          <Route path="methodology" element={<Methodology />} />
          <Route path="*" element={<PageHeader title="Page not found" action={<ActionLink to="/">Back to Overview</ActionLink>}>Choose an available workspace from the navigation.</PageHeader>} />
        </Route>
      </Routes>
    </BrowserRouter>
  </StrictMode>,
)
