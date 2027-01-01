import { createRoot } from 'react-dom/client'
import Admin from './Admin.jsx'
import Partner from './Partner.jsx'
import './styles.css'

const isAdmin = window.location.pathname.startsWith('/admin')
createRoot(document.getElementById('root')).render(isAdmin ? <Admin /> : <Partner />)

if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js')
}
