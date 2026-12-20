import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { proposerMiseAJour, reinitialiserPwa } from "./etat";
import { MiseAJour } from "./MiseAJour";

afterEach(() => act(reinitialiserPwa));

describe("MiseAJour", () => {
  it("n'affiche rien sans nouvelle version", () => {
    const { container } = render(<MiseAJour />);
    expect(container).toBeEmptyDOMElement();
  });

  it("applique la nouvelle version à la demande", async () => {
    const appliquer = vi.fn();
    render(<MiseAJour />);
    act(() => proposerMiseAJour(appliquer));
    expect(screen.getByRole("status")).toHaveTextContent("nouvelle version");
    await userEvent.click(screen.getByRole("button", { name: /Mettre à jour/ }));
    expect(appliquer).toHaveBeenCalledOnce();
  });

  it("« Plus tard » referme sans recharger", async () => {
    const appliquer = vi.fn();
    render(<MiseAJour />);
    act(() => proposerMiseAJour(appliquer));
    await userEvent.click(screen.getByRole("button", { name: "Plus tard" }));
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
    expect(appliquer).not.toHaveBeenCalled();
  });
});
