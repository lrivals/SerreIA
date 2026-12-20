import { act, renderHook } from "@testing-library/react";
import { enregistrerSw } from "./enregistrer";
import { reinitialiserPwa, usePwa } from "./etat";

const majSw = vi.fn();
let options: { onNeedRefresh?: () => void; onRegisterError?: (e: unknown) => void } = {};
vi.mock("virtual:pwa-register", () => ({
  registerSW: (o: typeof options) => {
    options = o;
    return majSw;
  },
}));

afterEach(() => act(reinitialiserPwa));

describe("enregistrerSw", () => {
  it("propose la nouvelle version, qui s'active seulement à la demande", () => {
    const { result } = renderHook(() => usePwa());
    enregistrerSw();
    expect(result.current.mettreAJour).toBeNull();
    act(() => options.onNeedRefresh!());
    expect(majSw).not.toHaveBeenCalled();
    result.current.mettreAJour!();
    expect(majSw).toHaveBeenCalledWith(true);
  });

  it("signale un échec d'enregistrement sans casser la page", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    enregistrerSw();
    options.onRegisterError!(new Error("contexte non sécurisé"));
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });
});
