import React from "react";
import { ComponentProps } from "../types";
import prd from "../../docs/prd_cat_cafe.json";

export interface LandingPageProps extends ComponentProps {}

const LandingPage: React.FC<LandingPageProps> = ({ className, id, ariaLabel }) => {
  const { title, description, images } = prd as typeof prd;
  const placeholderImage = Array.isArray(images) && images.length > 0 ? images[0] : "https://via.placeholder.com/600x400";

  return (
    <section id={id} className={className} aria-label={ariaLabel}>
      <h1>{title}</h1>
      <p>{description}</p>
      <img src={placeholderImage} alt="Cat cafe placeholder" />
    </section>
  );
};

export default LandingPage;
