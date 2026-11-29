import type { TrainingSource, TrainsOnInputs } from './api'

/** The words for what is known about whether a model's vendor may train on what is sent to it,
 *  shared by Settings › Models (`TrainingChip`) and the composer's model picker. The fact itself
 *  comes from the gateway's one reader of it (`llm/model_facts`), on each model row. */

/** The chip's visible words, on a model whose vendor may train on what is sent to it. */
export const TRAINS_LABEL = 'May train on what you send'

type Fact = { trains_on_inputs?: TrainsOnInputs; trains_on_inputs_source?: TrainingSource }

/** What is known, in one sentence. `app` names what serves the model: the app, or the instance
 *  of it the row is listed under. Not declared is said as not declared, never as "does not
 *  train". */
export function trainingSentence(model: Fact, app: string): string {
  if (model.trains_on_inputs_source === 'this_machine') return 'Runs on this computer: nothing you send leaves it.'
  if (model.trains_on_inputs === true) return `${app} says its vendor may train on prompts and answers sent to this model.`
  if (model.trains_on_inputs === false) return `${app} says its vendor does not train on what you send.`
  return `${app} does not say whether its vendor trains on what you send.`
}

/** Why a private chat refuses such a model: the gateway's own refusal of its turn, in its words
 *  (`dashboard/chat_runner.refused_a_model_that_trains`). */
export function privateChatRefusal(mode: string, model: string): string {
  return `This chat is ${mode}, and ${model} is offered on terms that let its vendor train on what you send. Pick another model for this chat.`
}
