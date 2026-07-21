import React from 'react';
import { BrowserRouter as Router, Routes, Route } from 'react-router-dom';
import { LayoutDashboard, Activity, Package, BookOpen, Workflow, LayoutGrid, Trophy, Gauge } from 'lucide-react';
import AppShell from '@ds/AppShell.jsx';
import Dashboard from './components/Dashboard';
import ExecutableManagement from './components/ExecutableManagement';
import ExecutableRuns from './components/ExecutableRuns';
import SystemPerformance from './components/SystemPerformance';
import OntologyManagement from './components/OntologyManagement';
import ServiceManagement from './components/ServiceManagement';
import ServiceEditor from './components/ServiceEditor/ServiceEditor';
import DashboardBuilder from './components/DashboardBuilder';
import VVUQAccuracy from './components/VVUQAccuracy';

// Notifications are authored per-service on a workflow output in the Service Editor
// and materialised on upload — there is no standalone notifiable admin page.
const NAV_ITEMS = [
  { path: '/', icon: <LayoutDashboard size={20} />, label: 'Overview' },
  { path: '/ontology', icon: <BookOpen size={20} />, label: 'Ontology' },
  { path: '/executables', icon: <Package size={20} />, label: 'Executable' },
  { path: '/services', icon: <Workflow size={20} />, label: 'Services' },
  { path: '/dashboard-builder', icon: <LayoutGrid size={20} />, label: 'Dashboards' },
  { path: '/executable-runs', icon: <Activity size={20} />, label: 'Executable Performance' },
  { path: '/system-performance', icon: <Gauge size={20} />, label: 'System Performance' },
  { path: '/vvuq-accuracy', icon: <Trophy size={20} />, label: 'VVUQ Accuracy' },
];

function App() {
  return (
    <Router>
      <AppShell
        brand={{ title: 'Management', icon: <Activity size={22} /> }}
        navSections={[{ items: NAV_ITEMS }]}
        user={{ name: 'Admin User', email: 'admin@hdt.system' }}
      >
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/ontology" element={<OntologyManagement />} />
          <Route path="/executables" element={<ExecutableManagement />} />
          <Route path="/services" element={<ServiceManagement />} />
          <Route path="/services/new" element={<ServiceEditor />} />
          <Route path="/services/:serviceSlug/edit" element={<ServiceEditor />} />
          <Route path="/executable-runs" element={<ExecutableRuns />} />
          <Route path="/system-performance" element={<SystemPerformance />} />
          <Route path="/vvuq-accuracy" element={<VVUQAccuracy />} />
          <Route path="/dashboard-builder" element={<DashboardBuilder />} />
        </Routes>
      </AppShell>
    </Router>
  );
}

export default App;
