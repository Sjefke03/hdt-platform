import { smokeSuite } from './smoke.js';

// Every route registered in management_interface/src/App.jsx.
const routes = [
  '/',
  '/ontology',
  '/executables',
  '/services',
  '/services/new',
  '/services/sample-service/edit', // sample editor route
  '/executable-runs',
  '/system-performance',
  '/vvuq-accuracy',
  '/dashboard-builder',
];

smokeSuite('management_interface', routes);
