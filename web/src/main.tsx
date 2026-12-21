import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';
import { ScreenErrorBoundary } from './components/ScreenErrorBoundary';
import 'leaflet/dist/leaflet.css';
import './index.css';
import './components/navigation.css';

ReactDOM.createRoot(document.getElementById('root') as HTMLElement).render(
  <React.StrictMode>
    <ScreenErrorBoundary><App /></ScreenErrorBoundary>
  </React.StrictMode>
);
