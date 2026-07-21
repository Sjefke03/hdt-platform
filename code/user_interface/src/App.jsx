import React, { useEffect, useState } from 'react';
import { BrowserRouter as Router, Routes, Route } from 'react-router-dom';
import { Home, Layers, UploadCloud, User, Bell, Microscope, FlaskConical, Activity, Trophy } from 'lucide-react';
import AppShell from '@ds/AppShell.jsx';
import Dashboard from './components/Dashboard';
import ApiTesting from './components/testing/ApiTesting';
import ExecutableRunPanel from './components/ExecutableRunPanel';
import Services from './components/Services';
import DataUpload from './components/DataUpload';
import Profile from './components/Profile';
import Nudges from './components/Nudges';
import ManifestBuilder from './components/manifest/ManifestBuilder';
import DynamicServicePage from './components/DynamicServicePage';
import PredictionAccuracy from './components/PredictionAccuracy';
import UserSwitcher from './components/UserSwitcher';
import { useCurrentUser } from './context/CurrentUserContext';

const API_BASE = import.meta.env.VITE_API_URL || '';

const TOP_ITEMS = [
  { path: '/', icon: <Home size={20} />, label: 'Dashboard' },
  { path: '/profile', icon: <User size={20} />, label: 'Profile' },
  { path: '/services', icon: <Layers size={20} />, label: 'Services' },
  { path: '/data', icon: <UploadCloud size={20} />, label: 'Data Upload' },
  { path: '/nudges', icon: <Bell size={20} />, label: 'Notifications' },
  { path: '/prediction-accuracy', icon: <Trophy size={20} />, label: 'VVUQ' },
];

function App() {
  const { currentUserId } = useCurrentUser();
  const [enrolledServices, setEnrolledServices] = useState([]);

  useEffect(() => {
    fetch(`${API_BASE}/api/user/enrollments?user_id=${encodeURIComponent(currentUserId)}`)
      .then(r => r.json())
      .then(data => setEnrolledServices(data.enrollments || []))
      .catch(() => {});
  }, [currentUserId]);

  const enrolledItems = enrolledServices.map(e => ({
    path: `/service/${e.service_id}`,
    icon: <Microscope size={14} />,
    label: e.executable_id ?? e.service_id,
    exact: false,
  }));

  return (
    <Router>
      <AppShell
        brand={{ title: 'Your twin', icon: <Activity size={22} /> }}
        navSections={[{ items: TOP_ITEMS }, { items: enrolledItems }]}
        userMenu={<UserSwitcher />}
      >
        {/* Keyed on the selected user so switching remounts every screen → a clean
            re-fetch for the new user, even components that fetch with empty deps. */}
        <React.Fragment key={currentUserId}>
          <Routes>
            <Route path="/" element={<Dashboard userId={currentUserId} />} />
            <Route path="/services" element={<Services userId={currentUserId} />} />
            <Route path="/service/:serviceId" element={<DynamicServicePage userId={currentUserId} />} />
            <Route path="/data" element={<DataUpload userId={currentUserId} />} />
            <Route path="/profile" element={<Profile userId={currentUserId} />} />
            <Route path="/nudges" element={<Nudges userId={currentUserId} />} />
            <Route path="/manifest-builder" element={<ManifestBuilder />} />
            <Route path="/prediction-accuracy" element={<PredictionAccuracy userId={currentUserId} />} />
            <Route path="/executablerunpanel" element={<ExecutableRunPanel userId={currentUserId} />} />
            <Route path="/testing" element={<ApiTesting />} />
          </Routes>
        </React.Fragment>
      </AppShell>
    </Router>
  );
}

export default App;
