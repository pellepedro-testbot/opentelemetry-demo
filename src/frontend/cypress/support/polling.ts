// Copyright The OpenTelemetry Authors
// SPDX-License-Identifier: Apache-2.0

export const waitUntil = <T>(
  query: () => Cypress.Chainable<T>,
  predicate: (value: T) => boolean,
  description: string,
  timeoutMs = 30000,
  intervalMs = 1000
): Cypress.Chainable<T> => {
  let deadline = 0;
  const attempt = (): Cypress.Chainable<T> =>
    query().then(value => {
      if (predicate(value)) {
        return cy.wrap(value, { log: false });
      }
      if (Date.now() > deadline) {
        throw new Error(
          `Timed out after ${timeoutMs}ms waiting for ${description}; last value: ${JSON.stringify(value)}`
        );
      }
      return cy.wait(intervalMs, { log: false }).then(attempt);
    });
  return cy.then(() => {
    deadline = Date.now() + timeoutMs;
    return attempt();
  });
};
