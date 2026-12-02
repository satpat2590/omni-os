// Ports for the throwaway bridge and the second-origin preview; override if they are taken.
export const BRIDGE_PORT = Number(process.env.E2E_BRIDGE_PORT ?? 18766);
export const PREVIEW_PORT = Number(process.env.E2E_PREVIEW_PORT ?? 18767);
