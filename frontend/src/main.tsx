import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
// Fonts are bundled (OFL-1.1, @fontsource) so the dashboard makes no request off this machine.
import '@fontsource/inter/300.css'
import '@fontsource/inter/400.css'
import '@fontsource/inter/500.css'
import '@fontsource/inter/600.css'
import '@fontsource/inter/700.css'
import '@fontsource/outfit/400.css'
import '@fontsource/outfit/600.css'
import '@fontsource/outfit/700.css'
import '@fontsource/outfit/800.css'
import '@fontsource/outfit/900.css'
import '@fontsource/jetbrains-mono/400.css'
import '@fontsource/jetbrains-mono/500.css'
import '@fontsource/jetbrains-mono/600.css'
import './index.css'
import './styles/ui.css'
import App from './App.tsx'
import Guard, { PageError } from './components/Guard.tsx'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <Guard fallback={<PageError />}>
      <App />
    </Guard>
  </StrictMode>,
)
