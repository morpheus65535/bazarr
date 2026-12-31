declare namespace Task {
  // The result is ignored: a task only runs for its effects.
  type AnyCallable = (...args: never[]) => Promise<unknown>;
  export type Callable<T extends AnyCallable = AnyCallable> = T & {
    parameters: Parameters<T>;
    description: string;
    id: string;
  };

  export type Ref = string;
}
