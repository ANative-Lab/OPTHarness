import React from 'react'; import {createRoot} from 'react-dom/client'; import '../index.css';
function App(){return <iframe title="OPTHarness" src="/index.html" style={{width:'100%',height:'100vh',border:0}}/>} createRoot(document.getElementById('root')).render(<App/>);
