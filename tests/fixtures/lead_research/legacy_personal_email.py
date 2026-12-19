# Golden helper from Franco HEAD03562ef1; no application import or effects.
async def _write_personal_email(self, prospect) -> dict | None:
    """One grounded draft for one person. Facts in, one email out."""
    facts = [f'- Name: {prospect.full_name()}', f'- Title: {prospect.title}', f'- Company: {prospect.company}']
    if prospect.industry:
        facts.append(f'- Industry: {prospect.industry}')
    company = None
    if prospect.company_id:
        try:
            company = await self.state.get_company(prospect.company_id)
        except Exception:
            company = None
    if company:
        if company.description:
            facts.append(f'- What the company says about itself: {company.description}')
        if company.tech_stack:
            facts.append(f"- Tools detected on their website: {', '.join(company.tech_stack[:6])}")
        for signal in company.signals[:3]:
            facts.append(f"- Signal ({signal.get('type', 'signal')}): {signal.get('detail', '')}")
    if prospect.personalization_notes:
        facts.append(f'- Research notes: {prospect.personalization_notes}')
    prompt = self.brain.load_prompt('writer', product_name=self.config.product.name, product_description=self.config.product.description, product_benefits='\n'.join((f'- {b}' for b in self.config.product.key_benefits)), product_pricing=self.config.product.pricing, persona_name=self.config.persona.name, persona_company=self.config.persona.company, persona_role=self.config.persona.role, persona_tone=self.config.persona.tone) or ''
    if self.skills:
        prompt += '\n\n' + self.skills
    prompt += f"""\n\nWrite ONE cold email (the very first touch) to this specific person.\n\nFACTS — everything you know about them. Every claim about the prospect in\nyour email must come from these facts. If a fact isn't listed here, you\ndon't know it — do not invent funding rounds, mutual contacts, metrics,\nor anything else:\n{chr(10).join(facts)}\n\nRequirements:\n- Under 75 words. One specific observation from the FACTS above, one\n  question. No pitch, no product name.\n- Write the actual text (no merge variables — you know their name/company).\n- Subject: lowercase, 2-5 words.\n- Follow every STRICT EMAIL RULE above.\n\nReturn ONLY JSON: {{"subject": "...", "body": "..."}}"""
    result = await self.brain.think_json(prompt, session_id='franco-writer', agent='writer', task='personal_email')
    if not isinstance(result, dict):
        return None
    subject = str(result.get('subject') or '').strip()
    body = str(result.get('body') or '').strip()
    if not subject or not body:
        return None
    return {'subject': subject[:120], 'body': body[:2000]}
