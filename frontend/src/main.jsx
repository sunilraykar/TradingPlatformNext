import React from 'react';
import { createRoot } from 'react-dom/client';
import AuthGate from './auth/AuthGate.jsx';
import './styles.css';
import './typography.css';
import './design-system.css';

// Register the static-shell service worker only in production. It deliberately
// excludes HTML, API/auth responses, and WebSocket traffic from its cache.
if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch((error) => {
      console.error('PWA service worker registration failed:', error);
    });
  });
}

createRoot(document.getElementById('root')).render(
  <React.StrictMode>
    <AuthGate />
  </React.StrictMode>,
);