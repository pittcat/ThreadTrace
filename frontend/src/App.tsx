import { NavLink, Route, Routes } from 'react-router-dom'
import DailyView from './views/Daily'
import StoryView from './views/Story'
import TermsView from './views/Terms'
import SettingsView from './views/Settings'
import WeeklyView from './views/Weekly'
import MonthlyView from './views/Monthly'

export default function App() {
  return (
    <div className="shell">
      <nav className="topnav">
        <span className="brand">Thread<em>Trace</em></span>
        <NavLink to="/" end>日报</NavLink>
        <NavLink to="/weekly">周报</NavLink>
        <NavLink to="/monthly">月报</NavLink>
        <NavLink to="/terms">术语库</NavLink>
        <NavLink to="/settings">源与权重</NavLink>
      </nav>
      <Routes>
        <Route path="/" element={<DailyView />} />
        <Route path="/story/:id" element={<StoryView />} />
        <Route path="/weekly" element={<WeeklyView />} />
        <Route path="/monthly" element={<MonthlyView />} />
        <Route path="/terms" element={<TermsView />} />
        <Route path="/settings" element={<SettingsView />} />
      </Routes>
    </div>
  )
}
