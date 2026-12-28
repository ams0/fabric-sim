import React from 'react'
import ReactDOM from 'react-dom/client'
import '@xyflow/react/dist/style.css'
import './styles.css'
import App from './App'

async function app() {
  if (import.meta.env.MODE !== 'demo') return <App />
  const { default: Demo } = await import('./demo/Demo')
  return <Demo><App /></Demo>
}

void app().then((ui) =>
  ReactDOM.createRoot(document.getElementById('root')!).render(<React.StrictMode>{ui}</React.StrictMode>))
