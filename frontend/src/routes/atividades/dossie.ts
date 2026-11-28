import type { Aviso } from '../../Avisos'
import { ErroMCP } from '../../api/mcpClient'
import { enviarJson, type Credencial } from '../../api/rest'

/** Gera o dossiê (DOCX) da diligência de um prazo, baixa o arquivo e avisa a impressão digital registrada. */
export async function gerarDossie(cliente: Credencial | null, atividadeId: string | number, avisar: (aviso: Aviso) => void): Promise<void> {
  try {
    const r = await enviarJson<{ sha256_arquivo: string; arquivo_base64: string }>(cliente, '/atividades/dossie', { atividade_id: Number(atividadeId) })
    const bytes = Uint8Array.from(atob(r.arquivo_base64), c => c.charCodeAt(0))
    const url = URL.createObjectURL(new Blob([bytes], { type: 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' }))
    const link = document.createElement('a')
    link.href = url
    link.download = 'Dossiê do prazo.docx'
    link.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
    avisar({ tipo: 'sucesso', texto: `Dossiê gerado e baixado. Impressão digital registrada: ${r.sha256_arquivo.slice(0, 16)}…` })
  } catch (e) {
    avisar({ tipo: 'erro', texto: e instanceof ErroMCP ? e.message : 'Não foi possível gerar o dossiê. Tente de novo.' })
  }
}
