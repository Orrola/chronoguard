declare module 'virtual:chronoguard-artifacts' {
  const artifacts: import('./contracts').WorkspaceArtifacts
  export default artifacts
}

declare module 'virtual:chronoguard-diagnostics' {
  const diagnostics: import('./contracts').Resource<import('./contracts').ExperimentDiagnostics>
  export default diagnostics
}
