import { NavLink, Route, Routes } from "react-router-dom";
import Dashboard from "./pages/Dashboard";
import Discrepancies from "./pages/Discrepancies";
import DiscrepancyDetail from "./pages/DiscrepancyDetail";
import Upload from "./pages/Upload";

export default function App() {
  return (
    <>
      <header className="topbar">
        <span className="brand">Settlement &amp; Reconciliation Engine</span>
        <nav>
          <NavLink to="/" end>
            Dashboard
          </NavLink>
          <NavLink to="/discrepancies">Discrepancies</NavLink>
          <NavLink to="/upload">Upload</NavLink>
        </nav>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/discrepancies" element={<Discrepancies />} />
          <Route path="/discrepancies/:id" element={<DiscrepancyDetail />} />
          <Route path="/upload" element={<Upload />} />
          <Route path="*" element={<p>Page not found.</p>} />
        </Routes>
      </main>
    </>
  );
}
