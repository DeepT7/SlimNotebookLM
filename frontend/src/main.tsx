import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import 'katex/dist/katex.min.css';
import 'highlight.js/styles/github-dark.min.css';
import './styles/base.css';
import './styles/chat.css';
import './styles/modals.css';
import './styles/sidebar-mode.css';
import { App } from './App';

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
