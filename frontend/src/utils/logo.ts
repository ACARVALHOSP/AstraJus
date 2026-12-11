// A logo do escritório vai ao servidor como PNG ou JPEG de até 1 MB. O navegador reduz antes de enviar
// (maior lado 512 px), para que qualquer imagem razoável caiba no limite sem o usuário precisar editá-la.
import { LOGO_MAX_BYTES, dimensoesLogo, erroArquivoLogo } from '../routes/administracao/escritorio.ts'

const MARGEM = 0.95 // folga sob o limite do servidor

function emBlob(canvas: HTMLCanvasElement, tipo: string, qualidade?: number): Promise<Blob | null> {
  return new Promise(resolve => canvas.toBlob(resolve, tipo, qualidade))
}

/** Lê o arquivo, reduz e devolve o Blob a enviar. PNG continua PNG (preserva a transparência) enquanto couber;
 *  se ficar grande demais, vira JPEG sobre fundo branco. */
export async function prepararLogo(arquivo: File): Promise<Blob> {
  const erro = erroArquivoLogo(arquivo)
  if (erro) throw new Error(erro)
  let imagem: ImageBitmap
  try { imagem = await createImageBitmap(arquivo) } catch { throw new Error('Não foi possível ler essa imagem. Tente outro arquivo.') }
  try {
    const [largura, altura] = dimensoesLogo(imagem.width, imagem.height)
    const canvas = document.createElement('canvas')
    canvas.width = largura
    canvas.height = altura
    const ctx = canvas.getContext('2d')
    if (!ctx) throw new Error('Seu navegador não conseguiu preparar a imagem.')
    const limite = LOGO_MAX_BYTES * MARGEM
    if (arquivo.type === 'image/png') {
      ctx.drawImage(imagem, 0, 0, largura, altura)
      const png = await emBlob(canvas, 'image/png')
      if (png && png.size <= limite) return png
    }
    ctx.fillStyle = '#fff' // JPEG não tem transparência
    ctx.fillRect(0, 0, largura, altura)
    ctx.drawImage(imagem, 0, 0, largura, altura)
    for (const qualidade of [0.9, 0.75, 0.6]) {
      const jpeg = await emBlob(canvas, 'image/jpeg', qualidade)
      if (jpeg && jpeg.size <= limite) return jpeg
    }
    throw new Error('Não foi possível reduzir a imagem o bastante. Tente outra.')
  } finally {
    imagem.close?.()
  }
}
