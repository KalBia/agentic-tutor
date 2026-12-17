import { useState } from "react";
import ChatPanel from "./components/ChatPanel";
import UploadPanel from "./components/UploadPanel";
import { SessionSocket } from "./protocol";

export default function App() {
  // one socket per page: opened on the first message, see ChatPanel
  const [socket] = useState(() => new SessionSocket());
  const [materials, setMaterials] = useState<string[]>([]);

  return (
    <main className="app">
      <header>
        <h1>AASD Tutor</h1>
        <p className="muted">
          Upload your course materials, then start a session with the tutor.
        </p>
      </header>
      <div className="columns">
        <UploadPanel onUploaded={setMaterials} />
        <ChatPanel socket={socket} materials={materials} />
      </div>
    </main>
  );
}
