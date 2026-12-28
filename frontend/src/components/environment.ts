import { useOutletContext } from 'react-router-dom'
export function useEnvironment() { return useOutletContext<{ environment: string }>().environment }
