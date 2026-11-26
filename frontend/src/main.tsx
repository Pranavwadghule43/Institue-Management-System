import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import '@fontsource/ibm-plex-sans/latin-400.css';
import '@fontsource/ibm-plex-sans/latin-500.css';
import '@fontsource/ibm-plex-sans/latin-600.css';
import '@fontsource/ibm-plex-sans/latin-700.css';
import '@fontsource/ibm-plex-mono/latin-400.css';
import '@fontsource/ibm-plex-mono/latin-500.css';
import './styles/tokens.css';
import './styles/base.css';
import './styles/layout.css';
import './styles/components.css';
import './styles/pages.css';
import './styles/print.css';
import App from './App';

/* Gate 4: after a new deployment, a page opened earlier (or an old cached index.html) may ask for a hashed chunk that no
   longer exists. Vite reports that as 'vite:preloadError'; reload once to fetch the current index.html. The marker in
   sessionStorage prevents a reload loop if the chunk is genuinely missing. */
window.addEventListener('vite:preloadError', (event) => {
  try {
    const at = Number(sessionStorage.getItem('ims.chunkReload') ?? 0);
    if (Date.now() - at < 60_000) return; // already reloaded within the last minute: let the error show
    sessionStorage.setItem('ims.chunkReload', String(Date.now()));
  } catch {
    /* storage unavailable: still try one reload */
  }
  event.preventDefault();
  window.location.reload();
});

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
