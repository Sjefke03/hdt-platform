import { smokeSuite } from './smoke.js';

// Every route registered in user_interface/src/App.jsx.
const routes = [
  '/',
  '/services',
  '/service/edes-cgm-estimator', // sample dynamic service page
  '/data',
  '/profile',
  '/nudges',
  '/manifest-builder',
  '/prediction-accuracy',
  '/executablerunpanel',
  '/testing',
];

smokeSuite('user_interface', routes);
