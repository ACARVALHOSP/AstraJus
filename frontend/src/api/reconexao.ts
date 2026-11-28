import { ErroMCP } from './mcpClient.ts'

/** Só o servidor dizer 401 prova que o token não vale mais; aí ele sai do navegador. Rede fora, servidor
 *  reiniciando (deploy), erro 5xx ou limite de uso são passageiros: o token fica e a conexão é refeita. */
export const tokenFoiRecusado = (erro: unknown): boolean => erro instanceof ErroMCP && erro.status === 401

/** Espera antes da tentativa N (1, 2, 3...): 2 s, 4 s, 8 s, 16 s e, daí em diante, 30 s. */
export const esperaDaTentativa = (tentativa: number): number => Math.min(30_000, 2_000 * 2 ** Math.max(0, tentativa - 1))
