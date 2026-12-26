import { useCallback, useEffect, useState } from "react";
import { boardTransition, getBoard, sessionPipelines, type Board, type BoardPipeline } from "../api";

// Agent teams (OPE-96): the session's board — drives the rail section, the plan
// gate, and the expanded overlay. Refreshes with the same cycle as artifacts
// (session change + turn end) so items the agent just created appear. Also owns
// the board overlay + team-chat visibility state. Extracted from App.tsx.

export function useBoard(
  agent: string,
  surface: string,
  sessionId: string,
  browserRefreshKey: number,
  running: boolean,
) {
  const [board, setBoard] = useState<Board | null>(null);
  // Pipelines over this board: stage chains whose status derives from the stage
  // items. Refreshed with the board (a done transition advances the chain).
  const [pipelines, setPipelines] = useState<BoardPipeline[]>([]);
  const [boardOpen, setBoardOpen] = useState(false);
  const [boardDetailId, setBoardDetailId] = useState<number | null>(null);
  // # team chat overlay — opened from the team entry's chat row.
  const [chatTeam, setChatTeam] = useState<string | null>(null);

  useEffect(() => {
    if (surface !== "session" || agent === "chat") {
      setBoard(null);
      setPipelines([]);
      return;
    }
    getBoard(sessionId)
      .then(setBoard)
      .catch(() => setBoard(null));
    sessionPipelines(sessionId)
      .then(setPipelines)
      .catch(() => setPipelines([]));
  }, [agent, surface, sessionId, browserRefreshKey, running]);

  const refreshBoard = useCallback(() => {
    getBoard(sessionId).then(setBoard).catch(() => {});
    sessionPipelines(sessionId).then(setPipelines).catch(() => {});
  }, [sessionId]);

  const moveBoardItem = useCallback(
    async (item: number, to: string, comment = "") => {
      await boardTransition(sessionId, item, to, comment);
      await refreshBoard();
    },
    [sessionId, refreshBoard],
  );

  return {
    board,
    setBoard,
    pipelines,
    boardOpen,
    setBoardOpen,
    boardDetailId,
    setBoardDetailId,
    chatTeam,
    setChatTeam,
    refreshBoard,
    moveBoardItem,
  };
}