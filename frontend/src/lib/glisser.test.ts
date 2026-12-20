import { deposer, libelle, type CibleDepot } from "./glisser";

const cible = (): CibleDepot => ({
  emplacement: "z1-A2",
  code: "A2",
  onDropEspece: vi.fn(),
  onMovePlante: vi.fn(),
});

test("une espèce ouvre la plantation, une plante est déplacée, sauf sur son propre emplacement", () => {
  const c = cible();
  expect(deposer({ type: "espece", espece: "basilic" }, c)).toBe(true);
  expect(c.onDropEspece).toHaveBeenCalledWith("z1-A2", "basilic");

  const plante = { type: "plante", plante: "tomate-1", espece: "tomate" } as const;
  expect(deposer({ ...plante, emplacement: "z1-A2" }, c)).toBe(false);
  expect(c.onMovePlante).not.toHaveBeenCalled();
  expect(deposer({ ...plante, emplacement: "z1-A1" }, c)).toBe(true);
  expect(c.onMovePlante).toHaveBeenCalledWith("tomate-1", "z1-A2");

  expect(libelle({ type: "espece", espece: "basilic" })).toBe("l'espèce basilic");
  expect(libelle({ ...plante, emplacement: "z1-A1" })).toBe("la plante tomate de z1-A1");
});
