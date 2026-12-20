import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { Palette } from "./Palette";

function PaletteEtat({ especes }: { especes: string[] }) {
  const [autre, setAutre] = useState("");
  return <Palette especes={especes} autre={autre} onAutre={setAutre} />;
}

describe("Palette", () => {
  it("one draggable entry per species, reachable with the keyboard", () => {
    render(<PaletteEtat especes={["basilic", "tomate"]} />);
    expect(screen.getByText("Palette")).toBeInTheDocument();
    const tomate = screen.getByRole("button", { name: "Espèce tomate" });
    expect(tomate).toBe(screen.getByTestId("palette-tomate"));
    expect(tomate).toHaveAttribute("aria-roledescription", "élément à glisser");
    expect(tomate).toHaveAttribute("tabindex", "0");
  });

  it("another species typed in becomes draggable, in lower case", () => {
    render(<PaletteEtat especes={[]} />);
    expect(screen.queryByText(/fraise/)).not.toBeInTheDocument();
    fireEvent.change(screen.getByPlaceholderText("autre espèce"), { target: { value: "Fraise" } });
    const fraise = screen.getByTestId("palette-autre");
    expect(fraise).toHaveAccessibleName("Espèce fraise");
    expect(fraise).toHaveAttribute("aria-roledescription", "élément à glisser");
  });
});
