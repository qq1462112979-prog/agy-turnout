import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { OpticalProvider } from './optical/react/index';
import './index.css';
import { App } from './App';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <OpticalProvider
      defaults={{ theme: 'oled', prism: 'on', ambient: 'on', font: 'geist' }}
      storageKey={false}
      injectSvgFilter={false}
      enableDelegatedSpotlights={true}
    >
      <App />
    </OpticalProvider>
  </StrictMode>
);
