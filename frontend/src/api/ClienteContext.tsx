import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { CHAVE_TOKEN, ClienteMCP } from './mcpClient'
import { esperaDaTentativa, tokenFoiRecusado } from './reconexao'

type StatusConexao = 'sem-token' | 'verificando' | 'conectado' | 'nao-conectado'

type ClienteContextValor = {
  cliente: ClienteMCP | null
  status: StatusConexao
  conectar: (token: string, lembrar: boolean) => Promise<void>
  esquecer: () => void
}

const ClienteContext = createContext<ClienteContextValor | null>(null)

export function ClienteProvider({ children }: { children: ReactNode }) {
  const [cliente, setCliente] = useState<ClienteMCP | null>(null)
  const [status, setStatus] = useState<StatusConexao>('sem-token')

  const conectar = useCallback(async (token: string, lembrar: boolean) => {
    setStatus('verificando')
    setCliente(null)
    const candidato = new ClienteMCP(token)
    try {
      await candidato.iniciar()
      setCliente(candidato)
      setStatus('conectado')
      try {
        if (lembrar) localStorage.setItem(CHAVE_TOKEN, token)
        else localStorage.removeItem(CHAVE_TOKEN)
      } catch {
        // armazenamento indisponível: segue conectado só nesta sessão
      }
    } catch (erro) {
      setCliente(null)
      setStatus('nao-conectado')
      // Só o token recusado (401) é esquecido. Servidor reiniciando ou sem rede não pode apagar o acesso salvo.
      if (tokenFoiRecusado(erro)) {
        try {
          localStorage.removeItem(CHAVE_TOKEN)
        } catch {
          // armazenamento indisponível
        }
      }
      throw erro
    }
  }, [])

  useEffect(() => {
    let salvo: string | null = null
    try {
      salvo = localStorage.getItem(CHAVE_TOKEN)
    } catch {
      // armazenamento indisponível: segue sem token salvo
    }
    if (!salvo) return
    // Falha passageira (deploy, rede): tenta de novo com espera crescente, e logo que a rede volta.
    let ativo = true, conectado = false, tentativa = 0
    let temporizador: number | undefined
    const tentar = () => {
      window.clearTimeout(temporizador)
      conectar(salvo, true).then(() => { conectado = true; tentativa = 0 }).catch(erro => {
        if (!ativo || tokenFoiRecusado(erro)) return
        temporizador = window.setTimeout(tentar, esperaDaTentativa(++tentativa))
      })
    }
    const aoVoltarRede = () => { if (!conectado) { tentativa = 0; tentar() } }
    window.addEventListener('online', aoVoltarRede)
    tentar()
    return () => { ativo = false; window.clearTimeout(temporizador); window.removeEventListener('online', aoVoltarRede) }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const esquecer = useCallback(() => {
    try {
      localStorage.removeItem(CHAVE_TOKEN)
    } catch {
      // armazenamento indisponível
    }
    setCliente(null)
    setStatus('sem-token')
  }, [])

  const valor = useMemo(() => ({ cliente, status, conectar, esquecer }), [cliente, status, conectar, esquecer])

  return <ClienteContext.Provider value={valor}>{children}</ClienteContext.Provider>
}

export function useCliente() {
  const contexto = useContext(ClienteContext)
  if (!contexto) throw new Error('useCliente precisa estar dentro de <ClienteProvider>')
  return contexto
}
