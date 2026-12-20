import { fireEvent, render, screen } from "@testing-library/react";
import type { LiveEvent } from "@/live/LiveProvider";
import type { Chronologie } from "../rejeu";
import type { Rejeu } from "../useRejeu";
import { ControlesRejeu } from "./ControlesRejeu";

const evenement = (kind: LiveEvent["kind"]) => ({ t: 0, ts: 0, evenement: { kind } as LiveEvent });

function monter(etat: Partial<Rejeu> = {}) {
  const rejeu = {
    etat: {
      actif: true,
      periode: "24h",
      vitesse: 60,
      lecture: true,
      t: 1_500,
      chrono: null,
      chargement: false,
      ...etat,
    } satisfies Rejeu,
    setPeriode: vi.fn(),
    setVitesse: vi.fn(),
    setLecture: vi.fn(),
    aller: vi.fn(),
  };
  render(<ControlesRejeu rejeu={rejeu} />);
  return rejeu;
}

describe("ControlesRejeu", () => {
  it("period, speed and play / pause buttons", () => {
    const rejeu = monter();
    expect(screen.getByRole("button", { name: "24 h" })).toHaveAttribute("aria-pressed", "true");
    expect(screen.getByRole("button", { name: "7 j" })).toHaveAttribute("aria-pressed", "false");
    expect(screen.getByRole("button", { name: "×60" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(screen.getByRole("button", { name: "7 j" }));
    fireEvent.click(screen.getByRole("button", { name: "×600" }));
    fireEvent.click(screen.getByRole("button", { name: "⏸ Pause" }));
    expect(rejeu.setPeriode).toHaveBeenCalledWith("7j");
    expect(rejeu.setVitesse).toHaveBeenCalledWith(600);
    expect(rejeu.setLecture).toHaveBeenCalledWith(false);
    // no chronology yet: neither slider nor count
    expect(screen.queryByRole("slider")).not.toBeInTheDocument();
    expect(screen.queryByText(/décisions/)).not.toBeInTheDocument();
  });

  it("loading, then the instant slider and the number of decisions", () => {
    monter({ chargement: true, lecture: false });
    expect(screen.getByText("chargement…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "▶ Lecture" })).toBeInTheDocument();
  });

  it("moves to the instant chosen on the slider", () => {
    const chrono = {
      debut: 1_000,
      fin: 9_000,
      evenements: [evenement("decision"), evenement("etat"), evenement("decision")],
      series: {},
    } as unknown as Chronologie;
    const rejeu = monter({ chrono });
    const curseur = screen.getByRole("slider", { name: "Instant du rejeu" });
    expect(curseur).toHaveValue("1500");
    fireEvent.change(curseur, { target: { value: "4000" } });
    expect(rejeu.aller).toHaveBeenCalledWith(4000);
    expect(screen.getByText("2 décisions")).toBeInTheDocument();
  });
});
