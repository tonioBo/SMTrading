import { Navigate, useLocation } from "react-router-dom";

/** the «Sestante» page was «/neurograph» before 02/12: old links and bookmarks land on it, query kept */
export function OldNeurographLink() {
  const { search } = useLocation();
  return <Navigate to={`/sestante${search}`} replace />;
}
