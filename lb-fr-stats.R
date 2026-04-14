library(tidyverse)
library(rvest)

# Main list of all recommendations
read_html("https://letterboxd.com/lbreddit/list/r-letterboxd-film-raffle/detail/") %>%
  # Since the comments on each film need the "more..." button, we have to extract
  # this metadata
  html_nodes("li.film-detail") %>%
  html_attr("data-object-id") %>%
  map(function(x) {
    # Get the full comment
    api_call = read_html(paste0("https://letterboxd.com/s/full-text/", x))
    title = api_call %>% html_nodes("p") %>% .[[1]] %>% html_text()
    # html_text2 converts <br/> to newline
    body = api_call %>% html_nodes("p") %>% .[[2]] %>% html_text2() %>%
      # Isolate just the movie name
      str_split("\n") %>% .[[1]] %>% str_split("\\|") %>% map(function(y) {
        y[2]
      }) %>% unlist() %>% str_trim()
    
    tibble(
      title = title,
      body = body
    )
  }) %>% bind_rows()

final_out = zout %>%
  # Some stuff shows up with a review attached, remove that
  mutate(body = str_replace(body, " review$", "")) %>%
  # Cases where people screwed up their recc and spelled it wrong, I manually
  # fixed all of these
  filter(!str_detect(body, "\\(\\)")) %>%
  bind_rows(read_csv("~/Downloads/bad_reccs.csv")) %>%
  # Final stats
  group_by(body) %>%
  summarize(n = n()) %>%
  arrange(-n, body) 

final_out %>%
  mutate(Year = str_extract(body, "(\\([0-9]{4}\\))$") %>%
           str_replace_all("\\(|\\)", "") %>% as.numeric()) %>%
  mutate(body = str_replace(body, " \\([0-9]{4}\\)$", "")) %>%
  rename(Title = body) %>%
  filter(n > 5) %>%
  mutate(Review = paste0("Times this film has been recommended: <strong>", n, "</strong>")) %>%
  select(Title, Year, Review) %>%
  write_csv("~/Downloads/recc_list.csv")
